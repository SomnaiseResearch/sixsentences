"""How the shared retrieval of a tool round ends it: stop the rounds or go on with the next."""

from contextlib import nullcontext
from types import SimpleNamespace
from typing import Any, cast

import pytest

from sixsentences_server.chat.limits import WEB_SEARCH_MAX
from sixsentences_server.chat.stages.retrieval import run_retrieval
from sixsentences_server.chat.stages.state import (
    NEXT_ROUND,
    STOP_ROUNDS,
    ToolLoopState,
    ToolRound,
    TurnContext,
    TurnRequest,
)
from sixsentences_server.chat.types import ToolStep
from sixsentences_server.connectors.websearch import WebSearchCallBudget


def _state(steps: list[ToolStep]) -> ToolLoopState:
    return ToolLoopState(
        steps=steps,
        extra_works=[],
        tools={"web_search": "description", "citation_graph": "description"},
        web_search_budget=WebSearchCallBudget(limit=WEB_SEARCH_MAX),
    )


def _round(tool: str, **decision: Any) -> ToolRound:
    return ToolRound(
        round_index=0, decision={"action": "tool", "tool": tool, **decision}, tool=tool, reason=""
    )


def _no_turn() -> tuple[TurnRequest, TurnContext]:
    """Request and context for exits reached before the retrieval reads either."""

    return cast(TurnRequest, None), cast(TurnContext, None)


def test_a_page_read_without_a_url_stops_the_rounds() -> None:
    request, context = _no_turn()
    tool_round = _round("read_webpage", url=" ")

    outcome = run_retrieval(request, context, _state([]), tool_round, [])

    assert outcome is STOP_ROUNDS
    assert tool_round.decision["query"] == ""


def test_a_citation_lookup_without_a_work_stops_the_rounds() -> None:
    request, context = _no_turn()
    tool_round = _round("citation_graph", direction="references")

    outcome = run_retrieval(request, context, _state([]), tool_round, [])

    assert outcome is STOP_ROUNDS
    assert tool_round.decision["query"] == ""


def test_a_repeated_citation_lookup_stops_the_rounds() -> None:
    request, context = _no_turn()
    earlier = ToolStep(tool="citation_graph", query="Cited_By:W1 ", reason="")
    tool_round = _round("citation_graph", direction="references", work_id="W1")

    outcome = run_retrieval(request, context, _state([earlier]), tool_round, [])

    assert outcome is STOP_ROUNDS
    assert tool_round.decision["query"] == "cited_by:W1"


def test_a_dry_web_search_below_the_minimum_goes_on_with_the_next_round(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dry = ToolStep(tool="web_search", query="terraform state", reason="", results=[])
    calls: list[str] = []

    def execute(
        _session: object, _run: object, tool: str, query: str, *_args: object, **_kw: object
    ):
        calls.append(f"{tool}:{query}")
        return dry, []

    retrieval = "sixsentences_server.chat.stages.retrieval"
    monkeypatch.setattr(f"{retrieval}._execute_tool_live", execute)
    monkeypatch.setattr(f"{retrieval}._pool_web_search_runtime", lambda *_args: nullcontext())
    monkeypatch.setattr(f"{retrieval}._attach_discovered_works", lambda *_args, **_kw: None)
    request = cast(
        TurnRequest,
        SimpleNamespace(
            session=None,
            run=None,
            pool=SimpleNamespace(cancel_check=None),
            question="terraform state",
            event_sink=None,
            web_search_query=None,
        ),
    )
    context = cast(
        TurnContext,
        SimpleNamespace(coverage_research_receipts=[], discovery_request="", works=[]),
    )
    state = _state([])

    outcome = run_retrieval(
        request, context, state, _round("web_search", query="terraform state"), []
    )

    assert outcome is NEXT_ROUND
    assert calls == ["web_search:terraform state"]
    assert state.steps == [dry]
