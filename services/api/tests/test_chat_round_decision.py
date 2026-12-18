"""How the decision of a tool round ends it: go on with the next round or stop the rounds."""

from typing import cast

import pytest

from sixsentences_server.chat.answer import answer_question
from sixsentences_server.chat.limits import RESEARCH_SEARCH_MAX, WEB_SEARCH_MAX
from sixsentences_server.chat.stages.decision import _admit_tool
from sixsentences_server.chat.stages.state import (
    NEXT_ROUND,
    STOP_ROUNDS,
    RoundOutcome,
    ToolLoopState,
    TurnRequest,
)
from sixsentences_server.chat.types import ChatAnswer, ToolStep
from sixsentences_server.connectors.websearch import WebSearchCallBudget
from sixsentences_server.core.db import Project as ProjectRow
from sixsentences_server.core.db import Run, db_session, get_default_org, init_db
from sixsentences_server.corpus.duckdb_store import DuckDBCorpus
from sixsentences_server.llm.mock import mock_pool
from sixsentences_server.pipeline.run import execute_run


def _chat_handler(model: str, prompt: str) -> str:
    if "Sources" in prompt:
        return "Transformers rely on self-attention [W1]."
    if "PRISMA counts:" in prompt:
        return '{"summary":"The search is complete. Review the saved results.","complete":true}'
    if "Existing queries" in prompt:
        return '{"queries": []}'
    return '{"inclusion_criteria": [], "exclusion_criteria": [], "query_string": "transformer"}'


def _rounds_decided(
    corpus: DuckDBCorpus,
    monkeypatch: pytest.MonkeyPatch,
    outcomes: list[RoundOutcome],
    tool_rounds: int,
) -> tuple[list[int], ChatAnswer]:
    """Run a turn whose rounds the given outcomes decide; return the rounds and the answer."""

    decided: list[int] = []

    def decide(*_args: object) -> RoundOutcome:
        round_index = cast(int, _args[-1])
        decided.append(round_index)
        return outcomes[len(decided) - 1]

    monkeypatch.setattr(
        "sixsentences_server.chat.answer.count_tool_rounds", lambda *_args: tool_rounds
    )
    monkeypatch.setattr("sixsentences_server.chat.stages.rounds.decide_round", decide)
    init_db()
    pool = mock_pool(_chat_handler)
    with db_session() as session:
        org = get_default_org(session)
        project = ProjectRow(org_id=org.id, name="Round decision fixture")
        session.add(project)
        session.flush()
        run = Run(org_id=org.id, project_id=project.id, question="transformers", status="pending")
        session.add(run)
        session.flush()
        execute_run(
            session, run, corpus=corpus, pool=pool, query_override="transformer OR learning"
        )
        answer = answer_question(
            session, run, pool, "Explain self-attention.", allow_tools=False, verify=False
        )
    return decided, answer


def test_a_round_that_goes_on_leads_to_the_next_round(
    corpus: DuckDBCorpus, monkeypatch: pytest.MonkeyPatch
) -> None:
    decided, answer = _rounds_decided(
        corpus, monkeypatch, [NEXT_ROUND, NEXT_ROUND, NEXT_ROUND], tool_rounds=3
    )

    assert decided == [0, 1, 2]
    assert "self-attention" in answer.answer
    assert answer.tools_used == []


def test_a_round_that_stops_ends_the_rounds(
    corpus: DuckDBCorpus, monkeypatch: pytest.MonkeyPatch
) -> None:
    decided, answer = _rounds_decided(corpus, monkeypatch, [NEXT_ROUND, STOP_ROUNDS], tool_rounds=4)

    assert decided == [0, 1]
    assert "self-attention" in answer.answer


def _state(steps: list[ToolStep], tools: list[str]) -> ToolLoopState:
    return ToolLoopState(
        steps=steps,
        extra_works=[],
        tools=dict.fromkeys(tools, "description"),
        web_search_budget=WebSearchCallBudget(limit=WEB_SEARCH_MAX),
    )


def test_a_spent_search_budget_goes_on_with_the_next_round() -> None:
    """Admission returns before it reads the request, so none is needed."""

    searches = [
        ToolStep(tool="find_papers", query=f"query {i}", reason="")
        for i in range(RESEARCH_SEARCH_MAX)
    ]
    state = _state(searches, ["find_papers", "web_search", "cite"])

    outcome = _admit_tool(
        cast(TurnRequest, None),
        "",
        state,
        {"action": "tool", "tool": "find_papers", "query": "one more"},
        False,
        len(searches),
    )

    assert outcome is NEXT_ROUND
    assert set(state.tools) == {"cite"}


def test_the_web_search_ceiling_goes_on_with_the_next_round() -> None:
    """Admission returns before it reads the request, so none is needed."""

    searches = [
        ToolStep(tool="web_search", query=f"query {i}", reason="") for i in range(WEB_SEARCH_MAX)
    ]
    state = _state(searches, ["find_papers", "web_search"])

    outcome = _admit_tool(
        cast(TurnRequest, None),
        "",
        state,
        {"action": "tool", "tool": "web_search", "query": "one more"},
        False,
        len(searches),
    )

    assert outcome is NEXT_ROUND
    assert set(state.tools) == {"find_papers"}
