"""Writing the answer: its language, the product answer and calls sized to the budget."""

from datetime import UTC, datetime

from sqlalchemy.orm import Session

from sixsentences_server.chat.editing.tables import table_extraction_cost
from sixsentences_server.chat.knowledge import CAPABILITY_SYSTEM
from sixsentences_server.core.db import ChatMessageRow, Run
from sixsentences_server.core.locale import infer_response_language, response_language_instruction
from sixsentences_server.core.models import RunStatus, StageName, WorkRecord
from sixsentences_server.core.state import set_status
from sixsentences_server.core.textutil import strip_dashes
from sixsentences_server.llm.base import BudgetExceededError, LLMResponse
from sixsentences_server.llm.models import resolve_chat_model
from sixsentences_server.llm.pool import LLMPool
from sixsentences_server.pipeline.ask.persistence import _lock_ask_for_finalization
from sixsentences_server.pipeline.ask.streaming import _stream_ask_completion
from sixsentences_server.pipeline.ask_budget import ANSWER_MAX_TOKENS, AnswerBudget
from sixsentences_server.pipeline.run import RunRecorder


def _ask_response_language(run: Run) -> str:
    """Answer in the question's language, as a chat turn does.

    The interface language saved when the run was created only decides when
    the question itself does not clearly identify its language.
    """
    return infer_response_language(run.question, (run.config or {}).get("language"))


def _answer_capability_question(
    session: Session, run: Run, pool: LLMPool, recorder: RunRecorder
) -> None:
    """'What can you do' gets a product answer, not a literature scan."""
    response = _stream_ask_completion(
        pool,
        recorder,
        system=CAPABILITY_SYSTEM + response_language_instruction(_ask_response_language(run)),
        prompt=run.question,
        max_tokens=800,
        sources=0,
        reasoning=resolve_chat_model(
            (run.config or {}).get("model"), allow_locked=True
        ).reasoning_visible,
    )
    _lock_ask_for_finalization(session, run)
    session.add(
        ChatMessageRow(
            org_id=run.org_id,
            run_id=run.id,
            role="assistant",
            content=strip_dashes(response.text.strip()),
            citations=[],
            payload={
                "kind": "ask_answer",
                "sources_considered": 0,
                **({"reasoning": response.reasoning} if response.reasoning else {}),
            },
        )
    )
    set_status(run, RunStatus.COMPLETED)
    run.finished_at = datetime.now(UTC)
    recorder.emit(
        StageName.REPORT,
        "run_completed",
        {"mode": "ask", "sources_considered": 0, "capability_answer": True},
    )
    session.flush()


def _table_candidates(
    budget: AnswerBudget,
    candidates: list[WorkRecord],
    columns: list[str],
    evidence: dict[str, str],
    *,
    objective: str,
    minimum: int,
    adds: int,
) -> tuple[list[WorkRecord], float]:
    """The most candidates whose table fits beside the answer's share, with its projected cost.

    A table over fewer candidates than the requested comparison does not
    count; with none left the table is skipped.
    """
    for count in range(len(candidates), min(len(candidates), minimum) - 1, -1):
        if count < 2:
            break
        cost = table_extraction_cost(
            budget.pool, candidates[:count], columns, evidence, objective=objective
        )
        if budget.afford(cost, adds):
            return candidates[:count], cost
    return [], 0.0


def _answer_within_budget(
    budget: AnswerBudget,
    recorder: RunRecorder,
    parts: list[str],
    works: list[WorkRecord],
    slot: int | None,
    *,
    web_sources: int,
    reasoning: bool,
) -> tuple[LLMResponse, list[WorkRecord]] | None:
    """Write the answer over as many sources as the budget left can carry; None if it cannot.

    The first attempt is sized for the answer's first route. When the budget
    refuses a call of it, the route's fallback for an empty answer or the
    repair of an unusable one, the answer is sized once more against what is
    left, for the pricier of its first two routes, and written again.
    """
    for fallback in (False, True):
        count = budget.fit(parts, works, slot, fallback=fallback)
        if count is None:
            return None
        filled = list(parts)
        if slot is not None:
            filled[slot] = budget.sources(works, count)
        try:
            response = _stream_ask_completion(
                budget.pool,
                recorder,
                system=budget.system,
                prompt="\n\n".join(filled),
                max_tokens=ANSWER_MAX_TOKENS,
                sources=(count if slot is not None else 0) + web_sources,
                reasoning=reasoning,
            )
        except BudgetExceededError:
            continue
        return response, list(works[:count]) if slot is not None else []
    return None
