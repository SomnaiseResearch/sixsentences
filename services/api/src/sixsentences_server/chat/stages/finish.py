"""The end of a chat turn: write the answer, format and check it, then store it."""

import logging
import re
from dataclasses import dataclass
from typing import Any

from sixsentences_server.agent.actions import (
    control_only_workspace_actions,
    workspace_action_confirmation_text,
)
from sixsentences_server.chat.output.answer_text import (
    _extract_markdown_tables,
    _remove_false_tool_incapacity,
    _strip_internal_tool_syntax,
    _strip_selfmade_citations,
    _tidy_citations,
)
from sixsentences_server.chat.output.evidence import (
    _evidence_texts,
    _split_evidence,
    _web_evidence_texts,
)
from sixsentences_server.chat.sources.context import _thread_numbering
from sixsentences_server.chat.stages.state import TurnContext, TurnRequest
from sixsentences_server.chat.stages.synthesis import CHAT_SYSTEM, build_synthesis_prompt
from sixsentences_server.chat.turns import (
    _CHAT_TURN_ID,
    _chat_message_payload,
    _raise_if_chat_cancelled,
)
from sixsentences_server.chat.types import (
    ChatAnswer,
    ChatError,
    Citation,
    ClaimCheck,
    ToolStep,
    _emit_chat_event,
)
from sixsentences_server.chat.ui import data_table
from sixsentences_server.chat.work_ids import _ID_PATTERN, _normalize_work_id
from sixsentences_server.core.answer_output import complete_public_answer
from sixsentences_server.core.assistant_preferences import (
    assistant_answer_token_limit,
    assistant_system_instruction,
)
from sixsentences_server.core.db import ChatMessageRow
from sixsentences_server.core.locale import response_language_instruction
from sixsentences_server.core.models import WorkRecord
from sixsentences_server.core.textutil import strip_dashes
from sixsentences_server.llm.base import LLMCancelledError, LLMConfigError, LLMResponse
from sixsentences_server.verification.claims import verify_answer
from sixsentences_server.verification.nli import LLMEntailmentChecker

_ANSWER_LOGGER_NAME = "sixsentences_server.chat.answer"


@dataclass(frozen=True)
class FormattedAnswer:
    """The answer text after formatting, what formatting split off and the works it cites."""

    answer_text: str
    answer_evidence: list[dict[str, Any]]
    extracted_tables: list[dict[str, Any]]
    cited_ids: list[str]
    citations: list[Citation]
    postprocessing_failed: bool


@dataclass(frozen=True)
class ClaimVerification:
    """The claim checks of an answer and whether the checker failed."""

    checks: list[ClaimCheck]
    verification_failed: bool


def finish_turn(
    request: TurnRequest,
    context: TurnContext,
    history: str,
    evidence_request: bool,
    steps: list[ToolStep],
    extra_works: list[WorkRecord],
) -> ChatAnswer:
    """Write the answer of a turn whose tool rounds are over, check its claims and store it.

    HISTORY is the conversation before this turn; EVIDENCE_REQUEST says whether the question
    asked for evidence, so missing evidence is named in the prompt.
    """

    all_works = list({work.id: work for work in context.works + extra_works}.values())
    by_id = {w.id: w for w in all_works}
    synthesis_research_steps = [*context.coverage_research_receipts, *steps]
    synthesis = build_synthesis_prompt(
        request, context, history, evidence_request, steps, all_works, synthesis_research_steps
    )
    response = _write_answer(request, synthesis.prompt, steps, all_works)
    formatted = _format_answer(
        request, context.evidence_docs, response, steps, by_id, synthesis.workspace_actions
    )
    answer_text = _final_answer_text(
        formatted.answer_text, formatted.extracted_tables, request.response_language
    )
    verification = _verify_claims(
        request, answer_text, formatted.cited_ids, synthesis_research_steps, all_works
    )
    answer_payload = _answer_payload(response, steps, formatted, verification)
    _publish_answer(
        request, answer_text, formatted.cited_ids, answer_payload, verification.checks, all_works
    )
    _store_table_cards(request, formatted.extracted_tables)
    return ChatAnswer(
        answer=answer_text,
        reasoning=response.reasoning,
        citations=formatted.citations,
        sources_considered=len(all_works),
        tools_used=[s.tool for s in steps],
        evidence=formatted.answer_evidence,
        claims_checked=len(verification.checks),
        claims_supported=sum(1 for c in verification.checks if c.support == "supported"),
        claims_flagged=sum(1 for c in verification.checks if c.support != "supported"),
        claim_checks=verification.checks,
    )


def _write_answer(
    request: TurnRequest, prompt: str, steps: list[ToolStep], all_works: list[WorkRecord]
) -> LLMResponse:
    """Call the model for the answer; a configuration failure becomes a ChatError.

    Its warning goes to the logger of the answer turn, sixsentences_server.chat.answer.
    """

    # A streamed SQLite action pool records provider usage in this session.
    # Release that writer before the durable event sink opens its short
    # transaction. Synchronous calls and PostgreSQL keep their wider rollback
    # boundary; PostgreSQL records usage in isolated transactions already.
    if request.event_sink is not None and request.session.get_bind().dialect.name == "sqlite":
        request.session.commit()
    _emit_chat_event(
        request.event_sink,
        "answer.started",
        {
            "phase": "writing",
            "label": (
                "Writing the answer from the retrieved passages and source record"
                if steps
                else "Writing the answer from the available evidence"
            ),
            "sources": len(all_works),
        },
    )
    try:
        response = complete_public_answer(
            request.pool,
            system=(
                CHAT_SYSTEM
                + response_language_instruction(request.response_language)
                + assistant_system_instruction(request.assistant_preferences)
            ),
            prompt=prompt,
            max_tokens=assistant_answer_token_limit(
                request.assistant_preferences,
                concise=800,
                balanced=1400,
                thorough=2200,
            ),
            on_reasoning=request.reasoning_sink,
            on_stream_reset=request.stream_reset_sink,
            require_completed_research_answer=any(
                step.tool in {"web_search", "read_webpage", "find_papers"} for step in steps
            ),
        )
        # In a streamed SQLite turn, the scoped action usage sink writes into
        # this session. Nothing except the final provider-usage row has been
        # staged since the pre-call commit above, so persist that actual spend
        # before a stop arriving at the provider-return boundary can trigger
        # the cancellation check and roll back user-visible answer work.
        if request.event_sink is not None and request.session.get_bind().dialect.name == "sqlite":
            request.session.commit()
        _raise_if_chat_cancelled(request.pool)
    except LLMConfigError as exc:
        logging.getLogger(_ANSWER_LOGGER_NAME).warning(
            "chat synthesis failure reason=llm_configuration_error task=chat "
            "run_id=%s turn_id=%s error_class=%s cause_class=%s",
            request.run.id,
            _CHAT_TURN_ID.get() or "none",
            type(exc).__name__,
            type(exc.__cause__).__name__ if exc.__cause__ is not None else "none",
        )
        raise ChatError(
            "The AI assistant is not available right now. Please try again shortly."
        ) from exc
    return response


def _format_answer(
    request: TurnRequest,
    evidence_docs: dict[str, tuple[int, list[str]]],
    response: LLMResponse,
    steps: list[ToolStep],
    by_id: dict[str, WorkRecord],
    workspace_actions: list[dict[str, Any]],
) -> FormattedAnswer:
    """Format the model text and collect its citations; formatting may fail, the answer not."""

    postprocessing_failed = False
    try:
        _raise_if_chat_cancelled(request.pool)
        # Evidence is split off the RAW text: its quotes must stay verbatim
        # (dash-preserving) so the reader can locate them on the page.
        body, answer_evidence = _split_evidence(
            _strip_internal_tool_syntax(response.text, language=request.response_language),
            evidence_docs,
        )
        # Tables leave the prose before dash-stripping (it would eat their
        # |---| separators) and return as interactive cards after the answer.
        body, extracted_tables = _extract_markdown_tables(body)
        # The extraction tool already produced the authoritative grounded table.
        # Some models ignore the prose instruction and repeat it as Markdown in
        # the closing answer. Keep that prose stripped, but never persist a
        # redundant second table artifact.
        if any(
            step.tool == "extract_data" and step.status != "failed" and step.results
            for step in steps
        ):
            extracted_tables = []
        answer_text = _remove_false_tool_incapacity(
            strip_dashes(_tidy_citations(body)),
            language=request.response_language,
        )
        if any(s.tool in ("cite", "export_works") for s in steps):
            answer_text = _strip_selfmade_citations(answer_text)
        is_control_only_handoff = control_only_workspace_actions(workspace_actions)
        if workspace_actions and (
            all(step.tool == "workspace_action" for step in steps) or is_control_only_handoff
        ):
            # A proposal card has not executed yet. Models occasionally turn
            # "ready for confirmation" into "I created it", which makes the
            # subsequent confirmation state look broken. Preference and settings
            # controls must also never inherit contradictory model prose such as
            # claiming that a connector visible in the card is unavailable.
            answer_text = workspace_action_confirmation_text(
                workspace_actions,
                language=request.response_language,
            )

        table_text = " ".join(
            cell
            for table in extracted_tables
            for row in [table["columns"], *table["rows"]]
            for cell in row
        )
        cited_ids = [
            wid
            for wid in dict.fromkeys(
                _normalize_work_id(value)
                for value in _ID_PATTERN.findall(answer_text + " " + table_text)
            )
            if wid in by_id
        ]
        citations = [Citation(id=wid, title=by_id[wid].title) for wid in cited_ids]
    except LLMCancelledError:
        raise
    except Exception:  # noqa: BLE001 - a generated answer must survive optional formatting
        logging.exception("chat answer postprocessing failed", extra={"run_id": request.run.id})
        postprocessing_failed = True
        answer_evidence = []
        extracted_tables = []
        answer_text = _remove_false_tool_incapacity(
            strip_dashes(
                _strip_internal_tool_syntax(response.text, language=request.response_language)
            ).strip(),
            language=request.response_language,
        )
        cited_ids = [
            wid
            for wid in dict.fromkeys(
                _normalize_work_id(value) for value in _ID_PATTERN.findall(answer_text)
            )
            if wid in by_id
        ]
        citations = [Citation(id=wid, title=by_id[wid].title) for wid in cited_ids]
    return FormattedAnswer(
        answer_text=answer_text,
        answer_evidence=answer_evidence,
        extracted_tables=extracted_tables,
        cited_ids=cited_ids,
        citations=citations,
        postprocessing_failed=postprocessing_failed,
    )


def _final_answer_text(
    answer_text: str, extracted_tables: list[dict[str, Any]], response_language: str
) -> str:
    """Give a table-only answer a heading and refuse an empty one."""

    if not answer_text.strip() and extracted_tables:
        # A valid table-only answer is not an empty completion. Its content is
        # published as editable cards below. Use a neutral heading rather than
        # claiming the card is already saved: a stop may arrive before its commit.
        answer_text = (
            "Tabelle"
            if response_language == "de" and len(extracted_tables) == 1
            else "Tabellen"
            if response_language == "de"
            else "Table"
            if len(extracted_tables) == 1
            else "Tables"
        )
    if not answer_text.strip():
        raise ChatError(
            "Die Antwort konnte nicht fertiggestellt werden. Bitte versuchen Sie es erneut."
            if response_language == "de"
            else "The answer could not be completed. Please try again."
        )
    return answer_text


def _verify_claims(
    request: TurnRequest,
    answer_text: str,
    cited_ids: list[str],
    synthesis_research_steps: list[ToolStep],
    all_works: list[WorkRecord],
) -> ClaimVerification:
    """Claim-support firewall: check each cited sentence against its source.

    The source is the acquired full text where available, else the abstract.
    """

    checks: list[ClaimCheck] = []
    verification_failed = False
    web_evidence = _web_evidence_texts(synthesis_research_steps)
    cited_web_ids = {
        token.strip().casefold() for token in re.findall(r"\[([^\]]+)\]", answer_text)
    } & web_evidence.keys()
    cited_source_count = len(cited_ids) + len(cited_web_ids)
    if request.verify and cited_source_count:
        _raise_if_chat_cancelled(request.pool)
        _emit_chat_event(
            request.event_sink,
            "activity",
            {
                "phase": "verification",
                "label": f"Checking {cited_source_count} cited source"
                f"{'s' if cited_source_count != 1 else ''} against the answer",
            },
        )
        try:
            evidence_by_id = _evidence_texts(request.session, request.run.id, all_works)
            evidence_by_id.update(web_evidence)
            report = verify_answer(answer_text, evidence_by_id, LLMEntailmentChecker(request.pool))
            checks = [
                ClaimCheck(claim=v.claim, support=v.support.value, evidence_ids=v.evidence_ids)
                for v in report.verdicts
            ]
        except LLMCancelledError:
            raise
        except Exception:  # noqa: BLE001 - verification is a degradable safety layer
            logging.exception("chat claim verification failed", extra={"run_id": request.run.id})
            verification_failed = True
            checks = []
    return ClaimVerification(checks=checks, verification_failed=verification_failed)


def _answer_payload(
    response: LLMResponse,
    steps: list[ToolStep],
    formatted: FormattedAnswer,
    verification: ClaimVerification,
) -> dict[str, Any]:
    """The stored payload of the answer message: reasoning, tools, evidence and checks."""

    answer_payload: dict[str, Any] = {}
    if response.reasoning:
        answer_payload["reasoning"] = response.reasoning[:40_000]
    if steps:
        answer_payload["tools_used"] = [s.tool for s in steps]
    if formatted.answer_evidence:
        answer_payload["evidence"] = formatted.answer_evidence
    if verification.checks:
        # persisted so the claim badge and the inline flagging survive
        # a reload, not just the live response
        answer_payload["claims"] = {
            "checked": len(verification.checks),
            "flagged": [
                {"claim": c.claim, "support": c.support}
                for c in verification.checks
                if c.support != "supported"
            ],
        }
    if formatted.postprocessing_failed:
        answer_payload["postprocessing"] = {"status": "degraded"}
    if verification.verification_failed:
        answer_payload["verification"] = {"status": "unavailable"}
    return answer_payload


def _publish_answer(
    request: TurnRequest,
    answer_text: str,
    cited_ids: list[str],
    answer_payload: dict[str, Any],
    checks: list[ClaimCheck],
    all_works: list[WorkRecord],
) -> None:
    """Stream the final text, store the answer message and report the completed answer."""

    _raise_if_chat_cancelled(request.pool)
    if request.delta_sink is not None:
        # Publish only the validated, formatted answer, never a provider draft.
        request.delta_sink(answer_text)
    request.session.add(
        ChatMessageRow(
            org_id=request.run.org_id,
            run_id=request.run.id,
            role="assistant",
            content=answer_text,
            citations=cited_ids,
            payload=_chat_message_payload(answer_payload or None),
        )
    )
    request.session.flush()
    _emit_chat_event(
        request.event_sink,
        "answer.completed",
        {
            "label": "Answer grounded and ready",
            "sources": len(all_works),
            "claims_checked": len(checks),
            "claims_flagged": sum(1 for check in checks if check.support != "supported"),
        },
    )


def _store_table_cards(request: TurnRequest, extracted_tables: list[dict[str, Any]]) -> None:
    """Store each table the answer contained as an editable card below it."""

    for table in extracted_tables:
        resource = data_table(
            strip_dashes(table["title"]),
            [strip_dashes(c) for c in table["columns"]],
            [[strip_dashes(c) for c in row] for row in table["rows"]],
            request.run.id,
            numbering=_thread_numbering(request.session, request.run.id),
        )
        step = ToolStep(
            tool="make_table",
            query=table["title"] or "comparison table",
            reason="",
            results=[table],
        )
        request.session.add(
            ChatMessageRow(
                org_id=request.run.org_id,
                run_id=request.run.id,
                role="tool",
                content=step.summary,
                payload=_chat_message_payload(
                    {
                        **step.model_dump(),
                        "table": table,
                        **resource.payload(),
                    }
                ),
            )
        )
    if extracted_tables:
        request.session.flush()
