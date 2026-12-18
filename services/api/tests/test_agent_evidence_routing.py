"""Evidence routing and answer language for an ordinary German question.

The research agent is driven through ``answer_question`` and ``execute_ask``
with the model client replaced at the provider boundary. Every model request is
recorded, so the tests assert what the planner receives, which tools actually
run, how many searches a turn may cost and which response language the final
answer is told to use.
"""

import json
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from typing import Any

import pytest

from sixsentences_server.chat.answer import answer_question
from sixsentences_server.chat.limits import FORCED_SEARCH_ATTEMPTS, FORCED_SEARCH_TIMEOUT_SECONDS
from sixsentences_server.chat.sources.works import _attach_discovered_works
from sixsentences_server.chat.stages.synthesis import CHAT_SYSTEM
from sixsentences_server.chat.types import ToolStep
from sixsentences_server.config import Settings, get_settings
from sixsentences_server.connectors.openalex import OpenAlexClient, OpenAlexError
from sixsentences_server.connectors.websearch import WebSearchClient, WebSearchService
from sixsentences_server.core.db import ChatMessageRow, Org, Run, db_session, init_db
from sixsentences_server.core.locale import response_language_instruction
from sixsentences_server.core.models import WorkRecord
from sixsentences_server.llm.base import BudgetGovernor, LLMResponse, ModelRef
from sixsentences_server.llm.mock import MockClient
from sixsentences_server.llm.pool import LLMPool, RoutingConfig
from sixsentences_server.pipeline.ask.answer import _ask_response_language
from sixsentences_server.pipeline.ask.prompts import ASK_SYSTEM
from sixsentences_server.pipeline.ask.run import execute_ask

QUESTION = "Was ist terraform genau"
ROUTER_SYSTEM_PREFIX = "You are the routing brain"
QUERY_PROMPT_PREFIX = "Research request:"
SPECIALIST_HANDOFF_LABEL = "The request is ready for its matching specialist action."
ANSWER = "Terraform beschreibt Cloud-Infrastruktur als versionierten Code."
NOTHING_FOUND = "the search ran but returned no relevant sources"
SEARCH_UNAVAILABLE = "the search could not be completed in this turn"
WEB_SEARCH = {
    "action": "tool",
    "tool": "web_search",
    "query": "HashiCorp Terraform infrastructure as code overview",
    "reason": "A definition of a current tool needs current sources.",
}


class RecordingClient(MockClient):
    """Provider boundary stub: records every request and scripts the replies."""

    def __init__(self, router_decision: dict[str, Any], *, repeat: bool = False) -> None:
        super().__init__()
        self.router_decision = router_decision
        self.repeat = repeat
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
            scripted = self.router_decision if first or self.repeat else {"action": "answer"}
            return json.dumps(scripted)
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


@dataclass
class ResearchTools:
    """Scripted research tool outcomes and a record of every call.

    Each call takes the next outcome from ``outcomes`` ("hit", "empty" or
    "failed"); once the script is used up every call returns ``then``.
    """

    outcomes: list[str] = field(default_factory=list)
    then: str = "hit"
    calls: list[tuple[str, str]] = field(default_factory=list)

    def execute(self, tool: str, query: str, reason: str) -> tuple[ToolStep, list[WorkRecord]]:
        self.calls.append((tool, query))
        index = len(self.calls)
        outcome = self.outcomes[index - 1] if index <= len(self.outcomes) else self.then
        if outcome == "failed":
            failure = {
                "error": "the scholarly connector was temporarily unavailable",
                "error_code": "connector_failed",
                "retryable": True,
            }
            step = ToolStep(tool=tool, query=query, reason=reason, status="failed")
            step.results = [failure]
            return step, []
        if outcome == "empty":
            return ToolStep(tool=tool, query=query, reason=reason, results=[]), []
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

    def tools(self) -> list[str]:
        return [tool for tool, _query in self.calls]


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
def research(monkeypatch: pytest.MonkeyPatch) -> ResearchTools:
    """Replace research tool execution with the scripted recorder."""

    tools = ResearchTools()
    monkeypatch.setattr("sixsentences_server.chat.tools.execution._execute_tool", tools.execute)
    return tools


@pytest.fixture()
def sonar_spy(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Record any attempt to build or call the web search client."""

    attempts: list[str] = []

    def refuse_client(self: WebSearchClient, *args: object, **kwargs: object) -> None:
        attempts.append("client")
        raise AssertionError("the web search client was built without consent")

    def refuse_discover(self: WebSearchService, *args: object, **kwargs: object) -> list[object]:
        attempts.append("discover")
        raise AssertionError("web search ran without consent")

    monkeypatch.setattr(WebSearchClient, "__init__", refuse_client)
    monkeypatch.setattr(WebSearchService, "discover", refuse_discover)
    return attempts


def chat_turn(
    question: str,
    router_decision: dict[str, Any],
    *,
    repeat: bool = False,
    consent: bool = False,
    approved_query: str | None = None,
    sources: Sequence[WorkRecord] = (),
) -> tuple[list[dict[str, str]], list[dict[str, Any]], list[str]]:
    """Run one chat turn in a fresh conversation whose saved UI language is English."""

    init_db()
    client = RecordingClient(router_decision, repeat=repeat)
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
            web_search_query=approved_query,
        )
    return client.requests, events, answer.tools_used


def final_answer_request(
    requests: Sequence[dict[str, str]], prefix: str = CHAT_SYSTEM
) -> dict[str, str]:
    """Return the one final answer request."""

    [request] = [request for request in requests if request["system"].startswith(prefix)]
    return request


def test_german_question_without_sources_searches_before_answering_in_german(
    web_search_enabled: Settings, research: ResearchTools, sonar_spy: list[str]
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

    assert research.tools() == ["find_papers"] * 3
    assert tools_used == ["find_papers"] * 3
    assert sonar_spy == []
    updates = [event for event in events if event["event"] == "agent.update"]
    assert updates[0]["output"] == {"next_action": "tool"}
    assert SPECIALIST_HANDOFF_LABEL not in [event.get("label") for event in events]
    [started] = [event for event in events if event["event"] == "answer.started"]
    assert started["sources"] == 3

    final = final_answer_request(requests)
    assert response_language_instruction("de") in final["system"]
    assert "natural, professional English" not in final["system"]
    assert NOTHING_FOUND not in final["prompt"]
    assert SEARCH_UNAVAILABLE not in final["prompt"]


def test_withheld_web_search_choice_runs_once_as_a_scholarly_search(
    web_search_enabled: Settings, research: ResearchTools, sonar_spy: list[str]
) -> None:
    """A planner that keeps choosing the withheld web costs the floor, no more."""

    requests, events, tools_used = chat_turn(QUESTION, WEB_SEARCH, repeat=True)

    assert "web_search" not in offered_tools(router_requests(requests)[0]["system"])
    assert research.tools() == ["find_papers"] * 3
    assert WEB_SEARCH["query"] not in [query for _tool, query in research.calls]
    assert tools_used == ["find_papers"] * 3
    assert sonar_spy == []
    assert SPECIALIST_HANDOFF_LABEL not in [event.get("label") for event in events]
    assert response_language_instruction("de") in final_answer_request(requests)["system"]


def test_without_consent_the_real_executor_never_builds_the_web_search_client(
    web_search_enabled: Settings, sonar_spy: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only the scholarly index answers, however often the planner asks for the web."""

    searched: list[str] = []

    class FakeOpenAlex:
        def __init__(self, **_kwargs: object) -> None:
            pass

        def search(self, query: str, *, limit: int = 200, **_kwargs: object) -> list[WorkRecord]:
            searched.append(query)
            index = len(searched)
            return [WorkRecord(id=f"W27418096{index:02d}", title=f"Terraform study {index}")]

    for patch_target in (
        "sixsentences_server.chat.output.claims.OpenAlexClient",
        "sixsentences_server.chat.sources.works.OpenAlexClient",
        "sixsentences_server.chat.tools.execution.OpenAlexClient",
    ):
        monkeypatch.setattr(patch_target, FakeOpenAlex)
    _requests, _events, tools_used = chat_turn(QUESTION, WEB_SEARCH, repeat=True)

    assert sonar_spy == []
    assert len(searched) == 3
    assert tools_used == ["find_papers"] * 3


def test_explicit_web_request_with_confirmation_offers_and_uses_web_search(
    web_search_enabled: Settings, research: ResearchTools
) -> None:
    """Consent stays explicit, and a confirmed web request does reach Sonar."""

    requests, _events, _tools_used = chat_turn(
        "Suche im Internet, was Terraform genau ist",
        {"action": "answer"},
        consent=True,
    )

    offered = offered_tools(router_requests(requests)[0]["system"])
    assert {"web_search", "find_papers"} <= set(offered)
    assert research.tools()[0] == "web_search"
    assert response_language_instruction("de") in final_answer_request(requests)["system"]


def test_an_approved_one_shot_web_query_is_not_widened_into_scholarly_search(
    web_search_enabled: Settings, research: ResearchTools
) -> None:
    research.outcomes = ["empty"]
    requests, _events, _tools_used = chat_turn(
        "Suche im Internet, was Terraform genau ist",
        {"action": "answer"},
        consent=True,
        approved_query="HashiCorp Terraform documentation",
    )

    assert research.tools() == ["web_search"]
    assert NOTHING_FOUND in final_answer_request(requests)["prompt"]


def test_searches_that_find_nothing_end_after_two_attempts_with_an_honest_answer(
    web_search_enabled: Settings, research: ResearchTools
) -> None:
    research.then = "empty"
    requests, _events, tools_used = chat_turn(QUESTION, {"action": "answer"})

    assert research.tools() == ["find_papers"] * 2
    assert tools_used == ["find_papers"] * 2
    final = final_answer_request(requests)
    assert NOTHING_FOUND in final["prompt"]
    assert "cite nothing" in final["prompt"]
    assert response_language_instruction("de") in final["system"]


def test_a_failed_search_stops_the_forcing_and_the_answer_says_search_was_unavailable(
    web_search_enabled: Settings, research: ResearchTools
) -> None:
    research.then = "failed"
    requests, _events, _tools_used = chat_turn(QUESTION, {"action": "answer"})

    assert research.tools() == ["find_papers"]
    final = final_answer_request(requests)
    assert SEARCH_UNAVAILABLE in final["prompt"]
    assert "Do not say that no matching papers exist" in final["prompt"]
    assert NOTHING_FOUND not in final["prompt"]


def test_an_unconfigured_index_fails_fast_through_the_bounded_client(
    web_search_enabled: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The forced search uses a short timeout and stops after the refusal."""

    created: list[dict[str, object]] = []

    class RefusingOpenAlex(OpenAlexClient):
        def __init__(self, **kwargs: Any) -> None:
            created.append(kwargs)
            super().__init__(**kwargs)

        def search(self, query: str, *, limit: int = 200, **_kwargs: object) -> list[WorkRecord]:
            raise OpenAlexError("OpenAlex rejected the request (API key required).")

    for patch_target in (
        "sixsentences_server.chat.output.claims.OpenAlexClient",
        "sixsentences_server.chat.sources.works.OpenAlexClient",
        "sixsentences_server.chat.tools.execution.OpenAlexClient",
    ):
        monkeypatch.setattr(patch_target, RefusingOpenAlex)
    requests, _events, _tools_used = chat_turn(QUESTION, {"action": "answer"})

    assert len(created) == 1
    assert created[0]["timeout"] == FORCED_SEARCH_TIMEOUT_SECONDS
    assert created[0]["max_attempts"] == FORCED_SEARCH_ATTEMPTS
    assert SEARCH_UNAVAILABLE in final_answer_request(requests)["prompt"]


def test_one_hit_followed_by_empty_searches_stops_after_two_empty_attempts(
    web_search_enabled: Settings, research: ResearchTools
) -> None:
    """The three-search floor cannot turn one hit into a 32-search turn."""

    research.outcomes = ["hit"]
    research.then = "empty"
    requests, _events, tools_used = chat_turn(QUESTION, {"action": "answer"})

    assert research.tools() == ["find_papers"] * 3
    assert tools_used == ["find_papers"] * 3
    final = final_answer_request(requests)
    assert NOTHING_FOUND not in final["prompt"]
    assert "Sources (cite by id in [brackets])" in final["prompt"]


def test_small_talk_without_sources_is_answered_without_a_search(
    web_search_enabled: Settings, research: ResearchTools
) -> None:
    requests, _events, tools_used = chat_turn("Danke!", {"action": "answer"})

    assert research.calls == []
    assert tools_used == []
    assert NOTHING_FOUND not in final_answer_request(requests)["prompt"]


def test_an_information_request_with_sources_leaves_the_finish_to_the_planner(
    web_search_enabled: Settings, research: ResearchTools
) -> None:
    source = WorkRecord(
        id="W2741809807",
        title="Terraform and infrastructure as code in practice",
        year=2022,
        abstract="Terraform manages cloud resources as declarative code.",
    )
    requests, _events, tools_used = chat_turn(QUESTION, {"action": "answer"}, sources=[source])

    assert f"[{source.id}] {source.title}" in router_requests(requests)[0]["prompt"]
    assert research.calls == []
    assert tools_used == []
    assert response_language_instruction("de") in final_answer_request(requests)["system"]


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

    monkeypatch.setattr("sixsentences_server.pipeline.ask.search.OpenAlexClient", FakeOpenAlex)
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
    final = final_answer_request(client.requests, ASK_SYSTEM)
    assert response_language_instruction("de") in final["system"]
    assert answer.content == ANSWER
