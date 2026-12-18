"""Shared retrieval of a tool round: searches and page reads, findings and recoveries."""

from sixsentences_server.chat.limits import RESEARCH_SEARCH_MIN
from sixsentences_server.chat.sources.works import (
    _arxiv_discovery_from_tool_step,
    _arxiv_works_from_web_step,
    _attach_discovered_works,
    _hydrate_open_access_from_discovery,
)
from sixsentences_server.chat.stages.state import (
    NEXT_ROUND,
    STOP_ROUNDS,
    RoundOutcome,
    ToolLoopState,
    ToolRound,
    TurnContext,
    TurnRequest,
)
from sixsentences_server.chat.tools.catalog import _enable_work_tools
from sixsentences_server.chat.tools.decision import _search_call_count
from sixsentences_server.chat.tools.execution import _execute_tool_live, _pool_web_search_runtime
from sixsentences_server.chat.tools.papers import _save_paper_step, _show_paper_step
from sixsentences_server.chat.tools.steps import (
    _allowed_read_webpage_urls,
    _finish_tool_step_live,
    _start_tool_step_live,
)
from sixsentences_server.chat.turns import _raise_if_chat_cancelled
from sixsentences_server.chat.types import ToolStep
from sixsentences_server.connectors.websearch import web_search_failure_is_terminal
from sixsentences_server.core.models import WorkRecord


def run_retrieval(
    request: TurnRequest,
    context: TurnContext,
    state: ToolLoopState,
    tool_round: ToolRound,
    direct_urls: list[str],
) -> RoundOutcome:
    """Run a search or read tool through the shared retrieval path and record its findings.

    read_webpage and citation_graph first turn their arguments into the one query. An empty
    or repeated query and a dry call stop the rounds; a dry search below the minimum number
    of searches, like every call that found something, goes on with the next round.
    """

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
        return STOP_ROUNDS

    def _same_query(a: str, b: str) -> bool:
        # case/whitespace variants of the same call yield the same data
        return " ".join(a.lower().split()) == " ".join(b.lower().split())

    if any(s.tool == tool_round.tool and _same_query(s.query, query) for s in state.steps):
        return STOP_ROUNDS  # an identical repeat gains nothing: answer instead

    with _pool_web_search_runtime(request.pool, state.web_search_budget):
        step, found = _execute_tool_live(
            request.session,
            request.run,
            tool_round.tool,
            query,
            tool_round.reason,
            tool_round.round_index + 1,
            request.event_sink,
            allowed_read_urls=_allowed_read_webpage_urls(
                [*context.coverage_research_receipts, *state.steps],
                trusted_urls=direct_urls,
            ),
        )
    if tool_round.tool == "web_search":
        arxiv_hits = _arxiv_works_from_web_step(context.discovery_request or request.question, step)
        known_found = {work.id for work in found}
        found.extend(work for work in arxiv_hits if work.id not in known_found)
    _raise_if_chat_cancelled(request.pool)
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
        request.session,
        request.run,
        found,
        source=f"{tool_round.tool}-chat",
    )
    if found:
        _enable_work_tools(state.tools)
    _recover_failed_paper_actions(request, state, tool_round, step, found)
    if not step.results:
        if step.tool == "find_papers" and _search_call_count(state.steps) < RESEARCH_SEARCH_MIN:
            return NEXT_ROUND
        if step.tool == "web_search" and _search_call_count(state.steps) < RESEARCH_SEARCH_MIN:
            return NEXT_ROUND
        return STOP_ROUNDS  # a dry non-recoverable tool call: answer with what we have
    return NEXT_ROUND


def _recover_failed_paper_actions(
    request: TurnRequest,
    state: ToolLoopState,
    tool_round: ToolRound,
    step: ToolStep,
    found: list[WorkRecord],
) -> None:
    """Retry an earlier failed open or save once this step found an open-access copy."""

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
            request.session,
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
                request.session,
                failed_step.query,
                recovery_discoveries,
            ):
                continue
            state.recovered_paper_actions.add(action_key)
            recovery_reason = "the later scholarly web result supplied a verified open-access copy"
            retry_row = _start_tool_step_live(
                request.session,
                request.run,
                failed_step.tool,
                failed_step.query,
                recovery_reason,
                tool_round.round_index + 1,
                request.event_sink,
            )
            if failed_step.tool == "show_paper":
                recovered_step, recovered_payload = _show_paper_step(
                    request.session,
                    request.run,
                    request.pool,
                    failed_step.query,
                    request.question,
                    recovery_reason,
                    acquirer=request.acquirer,
                )
            else:
                recovered_step, recovered_payload = _save_paper_step(
                    request.session,
                    request.run,
                    failed_step.query,
                    recovery_reason,
                    acquirer=request.acquirer,
                )
            state.steps.append(recovered_step)
            _finish_tool_step_live(
                request.session,
                retry_row,
                recovered_step,
                iteration=tool_round.round_index + 1,
                extra_payload=recovered_payload or {},
                event_sink=request.event_sink,
            )
