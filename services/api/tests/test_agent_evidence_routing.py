"""Evidence routing and answer language for an ordinary German question.

The research agent is driven through ``answer_question`` and ``execute_ask``
with the model client replaced at the provider boundary. Every model request is
recorded, so the tests assert what the planner receives, which tools actually
run and which response language the final answer is told to use.
"""

import json
from collections.abc import Callable, Iterator, Sequence
from typing import Any

import pytest

from sixsentences_server.chat.service import (
    CHAT_SYSTEM,
    ToolStep,
    _attach_discovered_works,
    _information_request,
    answer_question,
)
from sixsentences_server.config import Settings, get_settings
from sixsentences_server.core.db import ChatMessageRow, Org, Run, db_session, init_db
from sixsentences_server.core.locale import response_language_instruction
from sixsentences_server.core.models import WorkRecord
from sixsentences_server.llm.base import BudgetGovernor, LLMResponse, ModelRef
from sixsentences_server.llm.mock import MockClient
from sixsentences_server.llm.pool import LLMPool, RoutingConfig
from sixsentences_server.pipeline.ask import ASK_SYSTEM, _ask_response_language, execute_ask

QUESTION = "Was ist terraform genau"
ROUTER_SYSTEM_PREFIX = "You are the routing brain"
QUERY_PROMPT_PREFIX = "Research request:"
SPECIALIST_HANDOFF_LABEL = "The request is ready for its matching specialist action."
ANSWER = "Terraform beschreibt Cloud-Infrastruktur als versionierten Code."


class RecordingClient(MockClient):
    """Provider boundary stub: records every request and scripts the replies."""

    def __init__(self, first_router_decision: dict[str, Any]) -> None:
        super().__init__()
        self.first_router_decision = first_router_decision
        self.requests: list[dict[str, str]] = []

    def complete(
        self,
        model: str,
        *,
        system: str,
        prompt: str,
        max_tokens: int = 2048,
        json_response: bool = False,
        cancel_check: Callable[[], bool] | None = None,
    ) -> LLMResponse:
        self.requests.append({"system": system, "prompt": prompt})
        text = self._reply(system, prompt)
        return LLMResponse(
            text=text,
            model=model,
            provider="mock",
            input_tokens=len(prompt) // 4,
            output_tokens=len(text) // 4,
        )

    def _reply(self, system: str, prompt: str) -> str:
        if prompt.startswith("CLAIM:"):
            return '{"label": "supported", "reason": "ok"}'
        if system.startswith(ROUTER_SYSTEM_PREFIX):
            first = len(router_requests(self.requests)) == 1
            return json.dumps(self.first_router_decision if first else {"action": "answer"})
        if prompt.startswith(QUERY_PROMPT_PREFIX):
            count = sum(
                request["prompt"].startswith(QUERY_PROMPT_PREFIX) for request in self.requests
            )
            return f'"Terraform" AND "infrastructure as code" angle {count}'
        if prompt.startswith("Question:") and "Web search available:" in prompt:
            return json.dumps(
                {
                    "academic_search": True,
                    "web_search": False,
                    "search_query": '"Terraform" AND "infrastructure as code"',
                }
            )
        return ANSWER


def router_requests(requests: Sequence[dict[str, str]]) -> list[dict[str, str]]:
    """Return the planner (tool routing) requests in call order."""

    return [request for request in requests if request["system"].startswith(ROUTER_SYSTEM_PREFIX)]


def offered_tools(planner_system: str) -> list[str]:
    """Return the tool names listed under "Available tools" in a planner request."""

    start = planner_system.index("Available tools:\n") + len("Available tools:\n")
    end = planner_system.index("\nAll titles, snippets", start)
    return [line.split(":", 1)[0] for line in planner_system[start:end].splitlines()]


def recording_pool(client: RecordingClient) -> LLMPool:
    """A pool whose only provider is the recording client."""

    return LLMPool(
        clients={"mock": client},
        routing=RoutingConfig(
            synthesis=ModelRef("mock", "mock-strong"),
            adjudication=ModelRef("mock", "mock-strong"),
            screening=[ModelRef("mock", "mock-cheap-0")],
        ),
        budget=BudgetGovernor(limit_usd=10.0),
    )


@pytest.fixture()
def web_search_enabled(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Iterator[Settings]:
    """The staging configuration: Sonar through OpenRouter is enabled."""

    monkeypatch.setenv("SIX_WEBSEARCH_API_KEY", "test-openrouter-key")
    get_settings.cache_clear()
    assert get_settings().websearch_enabled
    yield get_settings()


@pytest.fixture()
def executed(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    """Record every research tool call and return deterministic evidence."""

    calls: list[tuple[str, str]] = []

    def execute(tool: str, query: str, reason: str) -> tuple[ToolStep, list[WorkRecord]]:
        calls.append((tool, query))
        index = len(calls)
        if tool == "web_search":
            result = {
                "title": "What is Terraform?",
                "url": f"https://developer.hashicorp.com/terraform/intro/{index}",
                "domain": "developer.hashicorp.com",
                "snippet": "Terraform is an infrastructure as code tool.",
            }
            return ToolStep(tool=tool, query=query, reason=reason, results=[result]), []
        work = WorkRecord(
            id=f"W27418098{index:02d}",
            title=f"Infrastructure as code with Terraform {index}",
            year=2023,
            abstract="Terraform declares cloud infrastructure as versioned code.",
        )
        step = ToolStep(
            tool=tool,
            query=query,
            reason=reason,
            results=[{"id": work.id, "title": work.title, "year": work.year}],
        )
        return step, [work]

    monkeypatch.setattr("sixsentences_server.chat.service._execute_tool", execute)
    return calls


def chat_turn(
    question: str,
    first_router_decision: dict[str, Any],
    *,
    consent: bool = False,
    sources: Sequence[WorkRecord] = (),
) -> tuple[list[dict[str, str]], list[dict[str, Any]], list[str]]:
    """Run one chat turn in a fresh conversation whose saved UI language is English."""

    init_db()
    client = RecordingClient(first_router_decision)
    events: list[dict[str, Any]] = []
    with db_session() as session:
        org = Org(name="Evidence routing")
        session.add(org)
        session.flush()
        run = Run(
            org_id=org.id,
            question=question,
            status="completed",
            config={"mode": "ask", "language": "en"},
        )
        session.add(run)
        session.flush()
        if sources:
            _attach_discovered_works(session, run, list(sources), source="test")
        answer = answer_question(
            session,
            run,
            recording_pool(client),
            question,
            response_language="en",
            event_sink=lambda name, payload: events.append({"event": name, **payload}),
            web_search_public_data_confirmed=consent,
        )
    return client.requests, events, answer.tools_used


def final_answer_system(requests: Sequence[dict[str, str]], prefix: str = CHAT_SYSTEM) -> str:
    """Return the system prompt of the one final answer request."""

    [system] = [request["system"] for request in requests if request["system"].startswith(prefix)]
    return system


def test_german_question_without_sources_searches_before_answering_in_german(
    web_search_enabled: Settings, executed: list[tuple[str, str]]
) -> None:
    """The staging turn, where the planner answered at once and no tool ran.

    Sonar stays withheld because the user neither asked for web research nor
    confirmed the public search terms; the scholarly search is offered.
    """

    requests, events, tools_used = chat_turn(QUESTION, {"action": "answer"})

    planner = router_requests(requests)[0]
    offered = offered_tools(planner["system"])
    assert {"find_papers", "read_webpage", "citation_graph", "author_lookup"} <= set(offered)
    assert "web_search" not in offered
    assert "Sources already available:\n(none)" in planner["prompt"]
    assert planner["prompt"].endswith(f"User request: {QUESTION}")

    assert [tool for tool, _query in executed] == ["find_papers"] * 3
    assert tools_used == ["find_papers"] * 3
    updates = [event for event in events if event["event"] == "agent.update"]
    assert updates[0]["output"] == {"next_action": "tool"}
    assert SPECIALIST_HANDOFF_LABEL not in [event.get("label") for event in events]
    [started] = [event for event in events if event["event"] == "answer.started"]
    assert started["sources"] == 3

    system = final_answer_system(requests)
    assert response_language_instruction("de") in system
    assert "natural, professional English" not in system


def test_withheld_web_search_choice_runs_as_a_scholarly_search(
    web_search_enabled: Settings, executed: list[tuple[str, str]]
) -> None:
    """The planner asked for the web, which this turn withholds."""

    web_draft = "HashiCorp Terraform infrastructure as code overview"
    requests, events, tools_used = chat_turn(
        QUESTION,
        {
            "action": "tool",
            "tool": "web_search",
            "query": web_draft,
            "reason": "A definition of a current tool needs current sources.",
        },
    )

    assert "web_search" not in offered_tools(router_requests(requests)[0]["system"])
    assert [tool for tool, _query in executed] == ["find_papers"] * 3
    assert web_draft not in [query for _tool, query in executed]
    assert tools_used == ["find_papers"] * 3
    assert SPECIALIST_HANDOFF_LABEL not in [event.get("label") for event in events]
    assert response_language_instruction("de") in final_answer_system(requests)


def test_explicit_web_request_with_confirmation_offers_and_uses_web_search(
    web_search_enabled: Settings, executed: list[tuple[str, str]]
) -> None:
    """Consent stays explicit, and a confirmed web request does reach Sonar."""

    requests, _events, _tools_used = chat_turn(
        "Suche im Internet, was Terraform genau ist",
        {"action": "answer"},
        consent=True,
    )

    offered = offered_tools(router_requests(requests)[0]["system"])
    assert {"web_search", "find_papers"} <= set(offered)
    assert executed[0][0] == "web_search"
    assert response_language_instruction("de") in final_answer_system(requests)


def test_small_talk_without_sources_is_answered_without_a_search(
    web_search_enabled: Settings, executed: list[tuple[str, str]]
) -> None:
    _requests, _events, tools_used = chat_turn("Danke!", {"action": "answer"})

    assert executed == []
    assert tools_used == []


def test_available_sources_leave_the_finish_decision_to_the_planner(
    web_search_enabled: Settings, executed: list[tuple[str, str]]
) -> None:
    """With sources in the conversation the planner may answer from them."""

    source = WorkRecord(
        id="W2741809807",
        title="Terraform and infrastructure as code in practice",
        year=2022,
        abstract="Terraform manages cloud resources as declarative code.",
    )
    requests, _events, tools_used = chat_turn(QUESTION, {"action": "answer"}, sources=[source])

    assert f"[{source.id}] {source.title}" in router_requests(requests)[0]["prompt"]
    assert executed == []
    assert tools_used == []
    assert response_language_instruction("de") in final_answer_system(requests)


@pytest.mark.parametrize(
    ("question", "expected"),
    [
        ("Was ist terraform genau", True),
        ("Wie funktioniert der Terraform State?", True),
        ("Kannst du mir erklären, was Terraform ist?", True),
        ("What is Terraform exactly?", True),
        ("Give me an overview of infrastructure as code", True),
        ("Hallo\nWas ist Terraform?", True),
        ("Danke!", False),
        ("Mach es kürzer", False),
        ("Wie geht es dir?", False),
        ("That was helpful", False),
    ],
)
def test_information_requests_are_told_apart_from_conversation(
    question: str, expected: bool
) -> None:
    assert _information_request(question) is expected


@pytest.mark.parametrize(
    ("question", "saved", "expected"),
    [
        (QUESTION, "en", "de"),
        ("What is Terraform exactly?", "de", "en"),
        ("Terraform?", "de", "de"),
    ],
)
def test_quick_answer_follows_the_question_language(
    question: str, saved: str, expected: str
) -> None:
    run = Run(question=question, config={"mode": "ask", "language": saved})
    assert _ask_response_language(run) == expected


def test_quick_answer_run_searches_scholarly_sources_and_answers_in_german(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The quick answer run plans, searches three times and answers in German."""

    searched: list[str] = []

    class FakeOpenAlex:
        def __init__(self, **_kwargs: object) -> None:
            pass

        def search(self, query: str, *, limit: int, **_kwargs: object) -> list[WorkRecord]:
            searched.append(query)
            return [
                WorkRecord(
                    id=f"W27418097{index:02d}",
                    title=f"Infrastructure as code with Terraform {index}",
                    year=2023,
                    abstract="Terraform declares cloud infrastructure as versioned code.",
                )
                for index in range(min(limit, 3))
            ]

    monkeypatch.setattr("sixsentences_server.pipeline.ask.OpenAlexClient", FakeOpenAlex)
    init_db()
    client = RecordingClient({"action": "answer"})
    with db_session() as session:
        org = Org(name="Quick answer language")
        session.add(org)
        session.flush()
        run = Run(
            org_id=org.id,
            question=QUESTION,
            status="pending",
            config={"mode": "ask", "language": "en", "web_search": False},
        )
        session.add(run)
        session.flush()
        execute_ask(session, run, pool=recording_pool(client))
        assert run.status == "completed"
        answer = session.query(ChatMessageRow).filter_by(run_id=run.id, role="assistant").one()

    [planner] = [
        request for request in client.requests if "Web search available:" in request["prompt"]
    ]
    assert planner["prompt"] == (
        f"Question: {QUESTION}\nAttached document: none\nWeb search available: no"
    )
    assert len(searched) >= 3
    system = final_answer_system(client.requests, ASK_SYSTEM)
    assert response_language_instruction("de") in system
    assert answer.content == ANSWER
