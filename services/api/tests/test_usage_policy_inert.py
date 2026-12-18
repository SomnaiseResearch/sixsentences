"""Without a usage policy from an extension, metering answers and stores what it did before.

The profile, its weights, the usage window, the budgets, the reservations of AI actions,
the ledger rows, the usage estimate and the limit answers below were recorded from the
community before an extension could provide the usage policy, so a change that leaks
into the community path fails here. Each test also runs with an enabled extension whose
policy keeps every community decision, which has to change nothing either.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from extension_site import POLICY_VARIANTS, ExtensionSite
from fastapi.testclient import TestClient
from sqlalchemy import select

import sixsentences_server.core.entitlements as entitlements
import sixsentences_server.interviews.live as livemod
from sixsentences_server import extensions
from sixsentences_server.api.app import create_app
from sixsentences_server.api.shared.entitlements import _http_402
from sixsentences_server.config import Settings
from sixsentences_server.core.db import (
    CapacityReservationRow,
    CreditEventRow,
    LLMCallRow,
    Org,
    ProviderCostRow,
    db_session,
    init_db,
)
from sixsentences_server.core.entitlements import (
    EntitlementError,
    agent_tool_cost,
    ai_cost_budget_for_org,
    ai_cost_remaining_for_org,
    attach_action_usage_sink,
    begin_ai_action,
    capacity_budget_for_org,
    capacity_summary,
    charge_credits,
    check_credits,
    credits_remaining,
    extraction_cost,
    figure_cost,
    interview_analysis_cost,
    interview_live_minutes_cost,
    interview_minutes_cost,
    monthly_ai_spend,
    plan_for_org,
    question_cost,
    question_settlement_cost,
    record_provider_cost,
    search_capacity_estimate,
    search_cost,
    usage_cycle,
)
from sixsentences_server.core.plans import (
    COMMUNITY_PLAN,
    Capability,
    CapacityProfile,
    capacity_profile,
    screening_credits,
)
from sixsentences_server.interviews.companion import access as companion_access
from sixsentences_server.interviews.companion import (
    project_synthesis as companion_project_synthesis,
)
from sixsentences_server.llm.base import LLMUsage

PASSWORD = "StrongPass123!"


@pytest.fixture(params=["no extension", "neutral policy"])
def community(
    request: pytest.FixtureRequest, settings: Settings, extension_site: ExtensionSite
) -> Iterator[Settings]:
    """The community without extensions, or with a policy that keeps every decision."""
    if request.param == "neutral policy":
        extension_site.install("policy-variants", POLICY_VARIANTS)
        extension_site.enable("neutral_policy")
    else:
        extension_site.enable()
    extensions.loaded()
    init_db()
    yield settings


def _workspace(name: str = "Lab", **values: Any) -> int:
    """Create a workspace and return its id."""
    with db_session() as session:
        org = Org(name=name, **values)
        session.add(org)
        session.flush()
        return org.id


def _client() -> TestClient:
    """A signed-in owner of a new workspace."""
    client = TestClient(create_app())
    created = client.post(
        "/auth/register",
        json={"email": "ada@example.org", "password": PASSWORD, "name": "Ada", "org_name": "Lab"},
    )
    assert created.status_code == 201, created.text
    client.headers["Authorization"] = f"Bearer {created.json()['token']}"
    return client


def _usage(cost: float) -> LLMUsage:
    return LLMUsage(
        task="synthesis",
        provider="gemini",
        model="gemini-test",
        input_tokens=120,
        output_tokens=30,
        cost_usd=cost,
        cost_source="provider",
        duration_ms=15,
    )


def test_the_profile_and_its_weights_are_the_community_ones(community: Settings) -> None:
    org_id = _workspace()
    with db_session() as session:
        org = session.get(Org, org_id)
        assert org is not None
        plan = plan_for_org(org)

    assert plan is COMMUNITY_PLAN
    assert str(plan.tier) == "community"
    for profile in (plan, "community", "free", "anything"):
        assert capacity_profile(profile) == CapacityProfile()
    assert capacity_profile() == CapacityProfile()
    assert question_cost(1, plan=plan) == 60
    assert question_cost(1) == question_cost(1, plan="community") == 60
    assert (
        question_cost(2.5, plan=plan, input_chars=2000, context_size=50, output_chars=4200) == 248
    )
    assert (
        question_settlement_cost(
            2.5,
            plan=plan,
            input_chars=2000,
            requested_context_size=20,
            sources_considered=60,
            output_chars=4200,
        )
        == 64
    )
    tools = ["cite", "read_paper", "compare_papers", "other", "show_chart", "verify_claim"]
    tools += ["read_webpage", "x", "y", "z", "cite", "save_paper"]
    assert agent_tool_cost(tools, 1.5, plan=plan) == 271
    assert agent_tool_cost(5, plan=plan) == 57
    assert agent_tool_cost(0, plan=plan) == 0
    everything = {
        "screen": True,
        "live": True,
        "snowball": True,
        "semantic": True,
        "acquire": True,
        "full_text": True,
        "web_search": True,
        "exhaustive": True,
    }
    assert search_cost(2, plan=plan, document_count=3, import_count=2, **everything) == 1470
    assert search_cost(plan=plan) == 600
    assert figure_cost(plan) == 350
    assert extraction_cost(7, plan) == 84
    assert interview_minutes_cost(61_000, plan) == 10
    assert interview_analysis_cost(plan) == 120
    assert interview_live_minutes_cost(120_001, plan) == 750
    assert screening_credits(41, plan) == 30
    assert screening_credits(0, plan) == 0


def test_the_usage_window_is_the_anchored_month(community: Settings) -> None:
    created = datetime(2026, 1, 31, 10, 0, tzinfo=UTC)
    cases = [
        (
            Org(name="a", created_at=created),
            datetime(2026, 2, 15, 12, 0, tzinfo=UTC),
            (created, datetime(2026, 2, 28, 10, 0, tzinfo=UTC)),
        ),
        (
            Org(name="b", created_at=created),
            datetime(2026, 3, 1, 0, 0, tzinfo=UTC),
            (datetime(2026, 2, 28, 10, 0, tzinfo=UTC), datetime(2026, 3, 31, 10, 0, tzinfo=UTC)),
        ),
        (
            Org(name="c", created_at=created),
            datetime(2026, 3, 31, 10, 0, tzinfo=UTC),
            (datetime(2026, 3, 31, 10, 0, tzinfo=UTC), datetime(2026, 4, 30, 10, 0, tzinfo=UTC)),
        ),
        (
            Org(name="d", created_at=created, capacity_cycle_anchor=datetime(2026, 5, 10, 8, 30)),
            datetime(2026, 7, 9, 23, 59),
            (datetime(2026, 6, 10, 8, 30, tzinfo=UTC), datetime(2026, 7, 10, 8, 30, tzinfo=UTC)),
        ),
        (
            Org(name="e", created_at=datetime(2025, 12, 15, tzinfo=UTC)),
            datetime(2026, 1, 14, 23, 59, tzinfo=UTC),
            (datetime(2025, 12, 15, tzinfo=UTC), datetime(2026, 1, 15, tzinfo=UTC)),
        ),
    ]

    for org, now, window in cases:
        assert usage_cycle(org, now=now) == window


def test_budgets_and_availability_are_the_community_ones(community: Settings) -> None:
    org_id = _workspace()
    with db_session() as session:
        org = session.get(Org, org_id)
        assert org is not None
        assert capacity_budget_for_org(org) is None
        assert capacity_budget_for_org(org, COMMUNITY_PLAN) is None
        assert ai_cost_budget_for_org(org) == 25.0
        assert credits_remaining(session, org) is None
        assert check_credits(session, org, 10**9) is COMMUNITY_PLAN
        assert ai_cost_remaining_for_org(session, org) == 25.0
        assert search_capacity_estimate(session, org) == 0
        session.add(LLMCallRow(org_id=org_id, task="t", provider="gemini", model="m", cost_usd=3.5))
        session.add(
            ProviderCostRow(
                org_id=org_id,
                action_id="a",
                resource_type="figure",
                resource_id="1",
                task="figure",
                provider="google",
                model="m",
                cost_usd=1.25,
            )
        )
        session.flush()
        assert monthly_ai_spend(session, org_id) == 4.75
        assert ai_cost_remaining_for_org(session, org) == 20.25
        assert ai_cost_remaining_for_org(session, org, COMMUNITY_PLAN) == 20.25


def test_ai_actions_reserve_what_they_did(community: Settings) -> None:
    org_id = _workspace()
    with db_session() as session:
        org = session.get(Org, org_id)
        assert org is not None
        question = begin_ai_action(
            session, org, action="question", resource_type="run", resource_id="q"
        )
        search = begin_ai_action(
            session, org, action="search", resource_type="run", resource_id="s"
        )
        assert (question.cost_limit_usd, search.cost_limit_usd) == (6.25, 10.0)
        assert (question.reserved_credits, question.remaining_credits) == (0, 0)

    other_id = _workspace("Spent")
    with db_session() as session:
        org = session.get(Org, other_id)
        assert org is not None
        session.add(
            LLMCallRow(org_id=other_id, task="t", provider="gemini", model="m", cost_usd=24.9)
        )
        session.flush()
        nearly = begin_ai_action(
            session, org, action="search", resource_type="run", resource_id="n", reserve_credits=7
        )
        assert nearly.cost_limit_usd == pytest.approx(0.1)
        assert (nearly.reserved_credits, nearly.remaining_credits) == (7, 7)
        with pytest.raises(EntitlementError) as exhausted:
            begin_ai_action(session, org, action="figure", resource_type="figure", resource_id="1")
    assert (exhausted.value.code, str(exhausted.value)) == (
        "capacity_exhausted",
        "Community: monthly AI capacity is already committed. Wait for active work to finish.",
    )

    busy_id = _workspace("Busy")
    with db_session() as session:
        org = session.get(Org, busy_id)
        assert org is not None
        for index in range(18):
            session.add(
                CapacityReservationRow(
                    org_id=busy_id,
                    resource_type="writer",
                    resource_id=str(index),
                    action="writer_chat",
                    cost_limit_usd=0.01,
                )
            )
        session.flush()
        with pytest.raises(EntitlementError) as busy:
            begin_ai_action(session, org, action="question", resource_type="run", resource_id="b")
    assert (busy.value.code, str(busy.value)) == (
        "concurrency_limit",
        "Community: 18 AI actions are already active. "
        "Wait for one to finish before starting another.",
    )


def test_the_capacity_summary_reports_what_it_did(community: Settings) -> None:
    org_id = _workspace()
    with db_session() as session:
        org = session.get(Org, org_id)
        assert org is not None
        for action, credits in (("question", 120), ("figure", 30), ("custom_thing", 5)):
            session.add(CreditEventRow(org_id=org_id, action=action, credits=credits))
        session.add(
            CapacityReservationRow(
                org_id=org_id,
                action_id="held",
                resource_type="writer",
                resource_id="1",
                action="writer_chat",
                reserved_credits=40,
                remaining_credits=40,
                cost_limit_usd=2.0,
            )
        )
        session.add(
            LLMCallRow(org_id=org_id, task="t", provider="gemini", model="m", cost_usd=1.25)
        )
        session.add(
            LLMCallRow(
                org_id=org_id,
                action_id="held",
                task="t",
                provider="gemini",
                model="m",
                cost_usd=0.25,
            )
        )
        session.add(
            ProviderCostRow(
                org_id=org_id,
                action_id="other",
                resource_type="figure",
                resource_id="1",
                task="figure",
                provider="google",
                model="m",
                cost_usd=0.5,
            )
        )
        session.flush()
        summary = capacity_summary(session, org)
        window_end = usage_cycle(org)[1]

    assert window_end is not None
    assert summary == {
        "profile": "community",
        "workflow_units_used": 155,
        "workflow_units_reserved": 40,
        "workflow_units_limit": None,
        "workflow_units_remaining": None,
        "provider_budget_usd": 25.0,
        "provider_spent_usd": 2.0,
        "provider_reserved_usd": 1.75,
        "provider_remaining_usd": 21.25,
        "capacity_percent_used": 15.0,
        "capacity_percent_remaining": 85.0,
        "capacity_status": "healthy",
        "resets_at": window_end.isoformat(),
        "breakdown": [
            {"action": "question", "label": "Answers & chat", "units": 120},
            {"action": "figure", "label": "Scientific figures", "units": 30},
            {"action": "custom_thing", "label": "Custom Thing", "units": 5},
        ],
    }


def test_the_ledger_rows_are_written_as_before(community: Settings) -> None:
    org_id = _workspace()
    with db_session() as session:
        org = session.get(Org, org_id)
        assert org is not None
        charge_credits(session, org, action="question", credits=7, model="gemini-test")
        charge_credits(session, org, action="question", credits=0)
        record_provider_cost(
            session,
            org_id=org_id,
            action_id="figure-1",
            resource_type="figure",
            resource_id=3,
            task="figure",
            provider="google",
            model="image-model",
            cost_usd=-1.0,
            request_count=0,
        )
        shared = SimpleNamespace(on_usage=None)
        attach_action_usage_sink(
            session,
            shared,  # type: ignore[arg-type]
            org_id=org_id,
            action_id="chat-1",
            resource_type="writer",
            resource_id=9,
        )
        shared.on_usage(_usage(0.5))
    isolated = SimpleNamespace(on_usage=None)
    attach_action_usage_sink(
        None,
        isolated,  # type: ignore[arg-type]
        org_id=org_id,
        action_id="chat-2",
        resource_type="writer",
        resource_id=9,
    )
    isolated.on_usage(_usage(0.75))

    with db_session() as session:
        events = session.scalars(select(CreditEventRow)).all()
        costs = session.scalars(select(ProviderCostRow)).all()
        calls = session.scalars(select(LLMCallRow).order_by(LLMCallRow.id)).all()
        assert [(e.org_id, e.run_id, e.action, e.model, e.credits) for e in events] == [
            (org_id, None, "question", "gemini-test", 7)
        ]
        assert [
            (c.action_id, c.resource_type, c.resource_id, c.cost_usd, c.request_count)
            for c in costs
        ] == [("figure-1", "figure", "3", 0.0, 1)]
        assert [
            (
                c.action_id,
                c.resource_type,
                c.resource_id,
                c.task,
                c.input_tokens,
                c.output_tokens,
                c.cost_usd,
                c.cost_source,
            )
            for c in calls
        ] == [
            ("chat-1", "writer", "9", "synthesis", 120, 30, 0.5, "provider"),
            ("chat-2", "writer", "9", "synthesis", 120, 30, 0.75, "provider"),
        ]


@pytest.mark.parametrize(
    ("code", "status"),
    [
        ("capacity_exhausted", 429),
        ("concurrency_limit", 429),
        ("resource_limit", 429),
        ("action_capacity_limit", 429),
        ("entitlement_limit", 429),
        ("feature_not_in_plan", 403),
        ("capability_disabled", 403),
        ("unknown", 403),
    ],
)
def test_limit_answers_keep_their_status_and_body(
    community: Settings, code: str, status: int
) -> None:
    answer = _http_402(EntitlementError("Community: a limit.", code=code))

    assert (answer.status_code, answer.detail) == (
        status,
        {"error": "Community: a limit.", "code": code},
    )


def test_a_seat_limit_answers_as_before(community: Settings) -> None:
    client = _client()
    for index in range(24):
        added = client.post(
            "/orgs/current/users",
            json={"email": f"member{index}@example.org", "password": PASSWORD},
        )
        assert added.status_code == 201, added.text

    refused = client.post(
        "/orgs/current/users", json={"email": "one-more@example.org", "password": PASSWORD}
    )

    assert refused.status_code == 429
    assert refused.content == (
        b'{"detail":{"error":"Community: seat limit (25) reached","code":"resource_limit"}}'
    )


def _without_studio(org: Org) -> Any:
    """The community profile without the research studio and automation."""
    del org
    kept = tuple(
        capability
        for capability in COMMUNITY_PLAN.capabilities
        if capability not in {Capability.RESEARCH_STUDIO, Capability.AUTOMATION}
    )
    return COMMUNITY_PLAN.model_copy(update={"capabilities": kept})


def test_a_missing_capability_answers_as_before(
    community: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _client()
    key = client.post("/auth/api-keys", json={"name": "script", "scopes": ["research:read"]})
    assert key.status_code == 201, key.text
    monkeypatch.setattr(entitlements, "plan_for_org", _without_studio)

    study = client.post("/voice/studies", json={"title": "Interviews", "language": "en"})
    machine = TestClient(create_app()).get(
        "/projects", headers={"Authorization": f"Bearer {key.json()['api_key']}"}
    )

    assert study.status_code == 403
    assert study.content == (
        b'{"detail":{"error":"Community does not include research studio",'
        b'"code":"feature_not_in_plan"}}'
    )
    assert machine.status_code == 403
    assert machine.content == (
        b'{"detail":{"error":"Community does not include automation","code":"feature_not_in_plan"}}'
    )


def test_live_companion_limits_answer_as_before(
    community: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _client()
    created = client.post(
        "/interviews/live/sessions",
        json={
            "client_session_id": "desktop-session-0001",
            "title": "Research meeting",
            "language": "en",
            "consent": {"participants_notified": True, "notice_text": "Everyone agreed."},
        },
    )
    assert created.status_code == 201, created.text
    session_id = created.json()["id"]
    segment = {
        "client_event_id": "segment-0001",
        "channel": "microphone",
        "speaker": "Alex",
        "start_ms": 0,
        "end_ms": 1000,
        "text": "Terraform manages infrastructure as code.",
        "is_final": True,
    }
    appended = client.post(
        f"/interviews/live/sessions/{session_id}/segments", json={"segments": [segment]}
    )
    assert appended.status_code == 200, appended.text

    def refuse(*_args: Any, **_kwargs: Any) -> None:
        raise EntitlementError("Internal text.", code="capacity_exhausted")

    with monkeypatch.context() as patched:
        patched.setattr(livemod, "check_can_ask", refuse)
        ask = client.post(
            f"/interviews/live/sessions/{session_id}/ask",
            json={"client_request_id": "limit-0000000001", "question": "Summarize it."},
        )
    for patched_module in (companion_access, companion_project_synthesis, livemod):
        monkeypatch.setattr(patched_module, "plan_for_org", _without_studio)
    disabled = client.post(
        "/interviews/live/sessions",
        json={
            "client_session_id": "desktop-session-0002",
            "title": "Another meeting",
            "language": "en",
            "consent": {"participants_notified": True, "notice_text": "Everyone agreed."},
        },
    )

    assert ask.status_code == 429
    assert ask.content == (
        b'{"detail":{"code":"capacity_exhausted","message":"Live answer cannot start right now."}}'
    )
    assert disabled.status_code == 403
    assert disabled.content == (
        b'{"detail":{"code":"capability_disabled",'
        b'"message":"Live Companion is disabled by this deployment.",'
        b'"required_capability":"research_studio"}}'
    )


def test_the_usage_estimate_answers_as_before(community: Settings) -> None:
    client = _client()

    search = client.post("/usage/estimate", json={"mode": "search", "screen": True, "live": True})
    ask = client.post("/usage/estimate", json={"mode": "ask", "input_chars": 1200})

    assert (search.status_code, ask.status_code) == (200, 200)
    assert search.json() == {
        "level": "flexible",
        "percent": None,
        "percent_low": None,
        "percent_high": None,
        "records_reserved": 0,
        "factors": ["AI screening", "live discovery"],
        "note": "This is the maximum temporary allocation, not a fixed fee. Only actual AI "
        "processing uses capacity; unused allocation is released when the search finishes "
        "or is cancelled.",
    }
    assert ask.json() == {
        "level": "flexible",
        "percent": None,
        "percent_low": None,
        "percent_high": None,
        "records_reserved": 0,
        "factors": ["adaptive agent depth"],
        "note": "The range starts with a direct answer and grows with actual agent steps, "
        "sources read and answer depth.",
    }
