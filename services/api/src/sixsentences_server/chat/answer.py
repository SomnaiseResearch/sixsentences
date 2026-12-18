"""Grounded question-answering over a run's retrieved works.

This is the product's "evidence layer": a user asks a question about the
results and the model answers using ONLY the run's corpus works, citing them by
their canonical id. It is the same anti-hallucination stance as the rest of the
system (VISION.md #1/#6): the model is a reader over a closed source set, never
a knowledge source. The prompt forces citation-by-id and permits abstention;
the response is post-filtered so reported citations are real work ids that were
actually in the context.
"""

from collections.abc import Callable
from typing import Any

from sqlalchemy.orm import Session

from sixsentences_server.acquisition.service import Acquirer
from sixsentences_server.chat.limits import (
    RESEARCH_SEARCH_MIN,
    WEB_SEARCH_MAX,
)
from sixsentences_server.chat.sources.works import (
    _arxiv_discovery_from_tool_step,
    _arxiv_works_from_web_step,
    _attach_discovered_works,
    _hydrate_open_access_from_discovery,
)
from sixsentences_server.chat.stages.context import gather_context
from sixsentences_server.chat.stages.decision import decide_round
from sixsentences_server.chat.stages.finish import finish_turn
from sixsentences_server.chat.stages.handlers.dispatch import ROUND_HANDLERS
from sixsentences_server.chat.stages.opening import open_turn, read_shared_urls
from sixsentences_server.chat.stages.planning import (
    count_tool_rounds,
    plan_tools,
    research_before_rounds,
)
from sixsentences_server.chat.stages.request import validate_request
from sixsentences_server.chat.stages.state import RoundOutcome, ToolLoopState
from sixsentences_server.chat.tools.catalog import (
    _enable_work_tools,
)
from sixsentences_server.chat.tools.decision import (
    _search_call_count,
)
from sixsentences_server.chat.tools.execution import (
    _execute_tool_live,
    _pool_web_search_runtime,
)
from sixsentences_server.chat.tools.papers import (
    _save_paper_step,
    _show_paper_step,
)
from sixsentences_server.chat.tools.steps import (
    _allowed_read_webpage_urls,
    _finish_tool_step_live,
    _start_tool_step_live,
)
from sixsentences_server.chat.turns import (
    _raise_if_chat_cancelled,
)
from sixsentences_server.chat.types import (
    ChatAnswer,
    ChatEventSink,
)
from sixsentences_server.connectors.websearch import (
    WebSearchCallBudget,
    web_search_failure_is_terminal,
)
from sixsentences_server.core.db import Run
from sixsentences_server.llm.pool import LLMPool


def answer_question(
    session: Session,
    run: Run,
    pool: LLMPool,
    question: str,
    *,
    context_size: int | None = None,  # None = adaptive (the default)
    verify: bool = True,
    allow_tools: bool = True,
    acquirer: Acquirer | None = None,  # injected in tests; default = live OA service
    selection: dict[str, Any] | None = None,  # a passage marked in the reader
    response_language: str = "en",
    assistant_preferences: dict[str, Any] | None = None,
    event_sink: ChatEventSink | None = None,
    delta_sink: Callable[[str], None] | None = None,
    reasoning_sink: Callable[[str], None] | None = None,
    stream_reset_sink: Callable[[], None] | None = None,
    viewer_user_id: int | None = None,
    web_search_public_data_confirmed: bool = False,
    web_search_query: str | None = None,
    web_search_notice_version: str | None = None,
) -> ChatAnswer:
    request = validate_request(
        session,
        run,
        pool,
        question,
        context_size=context_size,
        verify=verify,
        allow_tools=allow_tools,
        acquirer=acquirer,
        selection=selection,
        response_language=response_language,
        assistant_preferences=assistant_preferences,
        event_sink=event_sink,
        delta_sink=delta_sink,
        reasoning_sink=reasoning_sink,
        stream_reset_sink=stream_reset_sink,
        viewer_user_id=viewer_user_id,
        web_search_public_data_confirmed=web_search_public_data_confirmed,
        web_search_query=web_search_query,
        web_search_notice_version=web_search_notice_version,
    )
    context, tools = gather_context(request)

    history = open_turn(request, context)

    # agentic loop: the model may route through tools before answering; every
    # step is persisted as a role="tool" message so the UI can show the work.
    # "What can you do" is about the product, never the literature: it skips
    # the tools entirely and answers from the self-knowledge section.
    state = ToolLoopState(
        steps=[],
        web_search_budget=WebSearchCallBudget(limit=WEB_SEARCH_MAX),
        extra_works=[],
        tools=tools,
    )
    direct_urls = read_shared_urls(request, context, state)
    plan = plan_tools(request, context, state)
    consumed_research_tools = research_before_rounds(
        request, context, history, state, direct_urls, plan
    )
    tool_rounds = count_tool_rounds(request, state, plan, consumed_research_tools)
    for round_index in range(len(state.steps), tool_rounds):
        decided = decide_round(request, context, history, state, plan, round_index)
        if isinstance(decided, RoundOutcome):
            if decided.next == "break":
                break
            continue
        tool_round = decided
        handler = ROUND_HANDLERS.get(tool_round.tool)
        if handler is not None:
            outcome = handler(request, context, state, tool_round)
            if outcome.answer is not None:
                return outcome.answer
            if outcome.next == "break":
                break
            continue

        # tools with richer arguments flatten into the dispatcher's one query
        if tool_round.tool == "read_webpage":
            tool_round.decision["query"] = str(
                tool_round.decision.get("url") or tool_round.decision.get("query") or ""
            ).strip()
        elif tool_round.tool == "citation_graph":
            # self-explanatory decision names map onto the index's filter
            # semantics ("cited_by" reads like the citing side but is not)
            raw_direction = str(tool_round.decision.get("direction", "citing")).strip()
            direction = {
                "citing": "cites",
                "cites": "cites",
                "references": "cited_by",
                "cited_by": "cited_by",
            }.get(raw_direction, "cites")
            graph_id = str(tool_round.decision.get("work_id", "")).strip()
            tool_round.decision["query"] = f"{direction}:{graph_id}" if graph_id else ""
        query = str(tool_round.decision.get("query", "")).strip()
        if not query:
            break

        def _same_query(a: str, b: str) -> bool:
            # case/whitespace variants of the same call yield the same data
            return " ".join(a.lower().split()) == " ".join(b.lower().split())

        if any(s.tool == tool_round.tool and _same_query(s.query, query) for s in state.steps):
            break  # an identical repeat gains nothing: answer instead

        with _pool_web_search_runtime(pool, state.web_search_budget):
            step, found = _execute_tool_live(
                session,
                run,
                tool_round.tool,
                query,
                tool_round.reason,
                round_index + 1,
                event_sink,
                allowed_read_urls=_allowed_read_webpage_urls(
                    [*context.coverage_research_receipts, *state.steps],
                    trusted_urls=direct_urls,
                ),
            )
        if tool_round.tool == "web_search":
            arxiv_hits = _arxiv_works_from_web_step(context.discovery_request or question, step)
            known_found = {work.id for work in found}
            found.extend(work for work in arxiv_hits if work.id not in known_found)
        _raise_if_chat_cancelled(pool)
        state.steps.append(step)
        if tool_round.tool == "web_search" and request.web_search_query is not None:
            state.tools.pop("web_search", None)
        if tool_round.tool == "web_search" and step.status == "failed" and step.results:
            error_code = str(step.results[0].get("error_code") or "")
            if web_search_failure_is_terminal(error_code):
                state.tools.pop("web_search", None)
        known = {w.id for w in context.works} | {w.id for w in state.extra_works}
        state.extra_works.extend(w for w in found if w.id not in known)
        _attach_discovered_works(
            session,
            run,
            found,
            source=f"{tool_round.tool}-chat",
        )
        if found:
            _enable_work_tools(state.tools)
        recovery_discoveries = list(found)
        failed_paper_steps = [
            candidate
            for candidate in state.steps[:-1]
            if candidate.tool in {"show_paper", "save_paper"}
            and candidate.results
            and candidate.results[0].get("error")
        ]
        for failed_step in failed_paper_steps:
            if direct_arxiv := _arxiv_discovery_from_tool_step(
                session,
                failed_step.query,
                step,
            ):
                recovery_discoveries.append(direct_arxiv)
        if recovery_discoveries:
            # A later web/arXiv discovery can repair stale corpus metadata
            # after an explicit save/open action failed earlier in this turn.
            # Retry the user's requested outcome immediately instead of ending
            # with the contradictory "found it, but cannot download it" state.
            for failed_step in failed_paper_steps:
                action_key = (failed_step.tool, failed_step.query)
                if action_key in state.recovered_paper_actions:
                    continue
                if not _hydrate_open_access_from_discovery(
                    session,
                    failed_step.query,
                    recovery_discoveries,
                ):
                    continue
                state.recovered_paper_actions.add(action_key)
                recovery_reason = (
                    "the later scholarly web result supplied a verified open-access copy"
                )
                retry_row = _start_tool_step_live(
                    session,
                    run,
                    failed_step.tool,
                    failed_step.query,
                    recovery_reason,
                    round_index + 1,
                    event_sink,
                )
                if failed_step.tool == "show_paper":
                    recovered_step, recovered_payload = _show_paper_step(
                        session,
                        run,
                        pool,
                        failed_step.query,
                        question,
                        recovery_reason,
                        acquirer=acquirer,
                    )
                else:
                    recovered_step, recovered_payload = _save_paper_step(
                        session,
                        run,
                        failed_step.query,
                        recovery_reason,
                        acquirer=acquirer,
                    )
                state.steps.append(recovered_step)
                _finish_tool_step_live(
                    session,
                    retry_row,
                    recovered_step,
                    iteration=round_index + 1,
                    extra_payload=recovered_payload or {},
                    event_sink=event_sink,
                )
        if not step.results:
            if step.tool == "find_papers" and _search_call_count(state.steps) < RESEARCH_SEARCH_MIN:
                continue
            if step.tool == "web_search" and _search_call_count(state.steps) < RESEARCH_SEARCH_MIN:
                continue
            break  # a dry non-recoverable tool call: answer with what we have

    return finish_turn(
        request, context, history, plan.evidence_request, state.steps, state.extra_works
    )
