"""An extension's usage policy decides profiles, windows, allowances and limit answers.

The fake policies of ``fixtures/extensions/sample_extension/policy_variants.py`` each
change one decision or fail in one way; the community ledger keeps doing the
accounting around them.
"""

from __future__ import annotations

import io
import json
import logging
import threading
import zipfile
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from api_seams import patch_api
from extension_site import POLICY_VARIANTS, SAMPLE, ExtensionSite
from fastapi.testclient import TestClient
from sqlalchemy import func, insert, select, text
from sqlalchemy.exc import OperationalError

import sixsentences_server.interviews.live as livemod
from sixsentences_server import extensions
from sixsentences_server.api.app import create_app
from sixsentences_server.api.shared.entitlements import _http_402
from sixsentences_server.config import Settings
from sixsentences_server.core.db import (
    CreditEventRow,
    LLMCallRow,
    Org,
    Project,
    ProviderCostRow,
    SurveyMessageRow,
    db_session,
    get_engine,
    init_db,
)
from sixsentences_server.core.entitlements import (
    EntitlementError,
    ai_cost_remaining_for_org,
    attach_action_usage_sink,
    begin_ai_action,
    capacity_budget_for_org,
    capacity_summary,
    charge_credits,
    check_action_cost,
    check_credits,
    credits_remaining,
    credits_used_this_month,
    plan_for_org,
    question_cost,
    question_settlement_cost,
    record_provider_cost,
    usage_cycle,
)
from sixsentences_server.core.plans import COMMUNITY_PLAN
from sixsentences_server.core.usage_policy import Allowance, CommunityUsagePolicy, limit_answer
from sixsentences_server.extensions import ExtensionError
from sixsentences_server.llm.base import LLMUsage
from sixsentences_server.llm.mock import mock_pool

PASSWORD = "StrongPass123!"


@pytest.fixture
def policies(settings: Settings, extension_site: ExtensionSite) -> Iterator[ExtensionSite]:
    """The policy variants and the sample extension, installed but not yet enabled."""
    del settings
    extension_site.install("policy-variants", POLICY_VARIANTS)
    extension_site.install("sample-extension", SAMPLE)
    yield extension_site


def _enable(site: ExtensionSite, *names: str) -> Any:
    """Enable ``names``, create every table and return the policy variants module."""
    site.enable(*names)
    extensions.loaded()
    init_db()
    from sample_extension import policy_variants

    return policy_variants


def _workspace(name: str = "Lab", **values: Any) -> int:
    with db_session() as session:
        org = Org(name=name, **values)
        session.add(org)
        session.flush()
        return org.id


def _events(org_id: int, *, credits: int, at: datetime) -> None:
    with db_session() as session:
        session.add(
            CreditEventRow(org_id=org_id, action="question", credits=credits, created_at=at)
        )


def _usage(cost: float) -> LLMUsage:
    return LLMUsage(
        task="synthesis",
        provider="gemini",
        model="gemini-test",
        input_tokens=10,
        output_tokens=5,
        cost_usd=cost,
        cost_source="provider",
        duration_ms=3,
    )


def _notes(org_id: int) -> list[str]:
    from sample_extension.models import notes

    with db_session() as session:
        rows = session.scalars(
            select(notes.c.body).where(notes.c.org_id == org_id).order_by(notes.c.id)
        )
        return list(rows)


def _client() -> TestClient:
    client = TestClient(create_app(), raise_server_exceptions=False)
    created = client.post(
        "/auth/register",
        json={"email": "ada@example.org", "password": PASSWORD, "name": "Ada", "org_name": "Lab"},
    )
    assert created.status_code == 201, created.text
    client.headers["Authorization"] = f"Bearer {created.json()['token']}"
    return client


def _survey_chat(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> tuple[str, Any]:
    """Create a survey and ask its assistant once, with a model that answers at once."""
    answer = json.dumps({"answer": "Nothing to change.", "actions": []})
    patch_api(monkeypatch, "_build_pool", lambda settings: mock_pool(lambda m, p: answer))
    survey = client.post(
        "/surveys",
        json={"title": "Workflow survey", "questions": [{"id": "q1", "title": "Why?"}]},
    )
    assert survey.status_code == 201, survey.text
    survey_id = survey.json()["public_id"]
    return survey_id, client.post(f"/surveys/{survey_id}/chat", json={"question": "Any gaps?"})


def test_extra_allowance_admits_work_beyond_the_window(policies: ExtensionSite) -> None:
    variants = _enable(policies, "metered_policy")
    org_id = _workspace()
    variants.EXTRA[org_id] = [100, 3.0]
    with db_session() as session:
        org = session.get(Org, org_id)
        assert org is not None
        assert plan_for_org(org) is variants.METERED
        assert capacity_budget_for_org(org) == 50
        assert check_credits(session, org, 150) is variants.METERED
        with pytest.raises(EntitlementError) as refused:
            check_credits(session, org, 151)
        assert credits_remaining(session, org) == 150
        assert ai_cost_remaining_for_org(session, org) == 5.0
        before = capacity_summary(session, org)
        search = begin_ai_action(session, org, action="search", resource_type="run", resource_id=1)
        summary = capacity_summary(session, org)

    assert (refused.value.code, dict(refused.value.details)) == (
        "capacity_exhausted",
        {"profile": "metered"},
    )
    assert search.cost_limit_usd == 5.0
    assert (before["provider_remaining_usd"], before["capacity_percent_remaining"]) == (5.0, 100.0)
    assert before["capacity_percent_used"] == 0.0
    assert (summary["workflow_units_limit"], summary["workflow_units_remaining"]) == (50, 150)
    assert (summary["provider_budget_usd"], summary["provider_remaining_usd"]) == (2.0, 0.0)


def test_extra_allowance_is_used_up_as_the_policy_records_it(
    policies: ExtensionSite, monkeypatch: pytest.MonkeyPatch
) -> None:
    variants = _enable(policies, "metered_policy")
    client = _client()
    org_id = int(client.get("/auth/me").json()["org_id"])
    variants.EXTRA[org_id] = [100, 0.0]

    _, first = _survey_chat(client, monkeypatch)
    after_first = list(variants.EXTRA[org_id])
    _, second = _survey_chat(client, monkeypatch)
    after_second = list(variants.EXTRA[org_id])
    _, third = _survey_chat(client, monkeypatch)

    assert (first.status_code, second.status_code) == (200, 200), (first.text, second.text)
    assert (after_first, after_second) == ([90, 0.0], [30, 0.0])
    assert third.status_code == 402
    assert third.json() == {
        "detail": {
            "error": "Metered: the operator-defined workflow capacity is exhausted.",
            "code": "capacity_exhausted",
            "hint": "more_capacity",
            "profile": "metered",
        }
    }
    with db_session() as session:
        assert credits_used_this_month(session, org_id) == 120


def test_record_learns_of_every_ledger_row_just_before_it_is_written(
    policies: ExtensionSite,
) -> None:
    variants = _enable(policies, "metered_policy")
    org_id = _workspace()
    with db_session() as session:
        org = session.get(Org, org_id)
        assert org is not None
        charge_credits(session, org, action="question", credits=7)
        charge_credits(session, org, action="question", credits=0)
        record_provider_cost(
            session,
            org_id=org_id,
            action_id="figure-1",
            resource_type="figure",
            resource_id=1,
            task="figure",
            provider="google",
            model="image",
            cost_usd=0.25,
        )
        pool = SimpleNamespace(on_usage=None)
        attach_action_usage_sink(
            session,
            pool,  # type: ignore[arg-type]
            org_id=org_id,
            action_id="chat-1",
            resource_type="writer",
            resource_id=1,
        )
        pool.on_usage(_usage(0.5))
    isolated = SimpleNamespace(on_usage=None)
    attach_action_usage_sink(
        None,
        isolated,  # type: ignore[arg-type]
        org_id=org_id,
        action_id="chat-2",
        resource_type="writer",
        resource_id=1,
    )
    isolated.on_usage(_usage(0.75))
    recorded = variants.RECORDED

    assert recorded == [
        (org_id, 7, 0.0, 0, 0.0),
        (org_id, 0, 0.25, 7, 0.0),
        (org_id, 0, 0.5, 7, 0.25),
        (org_id, 0, 0.75, 7, 0.75),
    ]
    assert _notes(org_id) == [
        "recorded 7 0.0",
        "recorded 0 0.25",
        "recorded 0 0.5",
        "recorded 0 0.75",
    ]


def test_record_runs_in_the_transaction_of_the_ledger_row(policies: ExtensionSite) -> None:
    variants = _enable(policies, "metered_policy")
    org_id = _workspace()

    with pytest.raises(RuntimeError, match="the operation failed later"), db_session() as session:
        org = session.get(Org, org_id)
        assert org is not None
        charge_credits(session, org, action="question", credits=5)
        raise RuntimeError("the operation failed later")

    assert [entry[1] for entry in variants.RECORDED] == [5]
    assert _notes(org_id) == []
    with db_session() as session:
        assert session.scalar(select(func.count()).select_from(CreditEventRow)) == 0


def test_a_cost_written_on_its_own_is_recorded_in_the_operation_on_postgresql(
    policies: ExtensionSite,
) -> None:
    _enable(policies, "metered_policy")
    org_id = _workspace()
    postgres = get_engine().dialect.name == "postgresql"

    with pytest.raises(RuntimeError, match="the operation failed later"), db_session() as session:
        isolated = SimpleNamespace(on_usage=None)
        attach_action_usage_sink(
            None,
            isolated,  # type: ignore[arg-type]
            org_id=org_id,
            action_id="chat-1",
            resource_type="writer",
            resource_id=1,
            operation_session=session,
        )
        isolated.on_usage(_usage(0.5))
        raise RuntimeError("the operation failed later")

    with db_session() as session:
        assert session.scalars(select(LLMCallRow.cost_usd)).all() == [0.5]
    assert _notes(org_id) == ([] if postgres else ["recorded 0 0.5"])


def _within(seconds: float, work: Callable[[], None]) -> None:
    """Run ``work`` and fail unless it ends within ``seconds``, cancelling any lock wait."""
    failures: list[BaseException] = []

    def run() -> None:
        try:
            work()
        except BaseException as exc:
            failures.append(exc)

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    worker.join(seconds)
    if worker.is_alive():
        with get_engine().connect() as connection:
            connection.execute(
                text(
                    "SELECT pg_cancel_backend(pid) FROM pg_stat_activity "
                    "WHERE datname = current_database() AND wait_event_type = 'Lock'"
                )
            )
        worker.join(seconds)
        pytest.fail(f"the metered operation still waited after {seconds} seconds")
    if failures:
        raise failures[0]


def _held_elsewhere(org_id: int) -> bool:
    """Whether another session fails to lock the workspace row at once."""
    with get_engine().connect() as other:
        try:
            other.execute(select(Org.id).where(Org.id == org_id).with_for_update(nowait=True))
        except OperationalError:
            return True
    return False


def test_a_policy_records_within_the_operation_that_holds_the_workspace(
    policies: ExtensionSite,
) -> None:
    """On PostgreSQL a record waits on nothing the metered operation holds.

    The operation holds the workspace row, locked for its accounting or referred
    to by a row it stores, and then the policy's own row, which its first record
    takes with NOWAIT; a record made in any other session would fail at once on
    that row. The policy also locks the workspace row with ``FOR NO KEY UPDATE``,
    which the foreign key checks of the costs written on their own pass.
    """
    if get_engine().dialect.name != "postgresql":
        pytest.skip("row locks exist only on PostgreSQL")
    variants = _enable(policies, "serialized_policy")
    from sample_extension.models import allowances

    org_id = _workspace()
    with db_session() as session:
        session.execute(insert(allowances).values(org_id=org_id))

    def operation() -> None:
        with db_session() as session:
            org = session.scalar(
                select(Org).where(Org.id == org_id).with_for_update(key_share=True)
            )
            assert org is not None
            assert _held_elsewhere(org_id)
            charge_credits(session, org, action="question", credits=5)
            shared = SimpleNamespace(on_usage=None)
            attach_action_usage_sink(
                session,
                shared,  # type: ignore[arg-type]
                org_id=org_id,
                action_id="chat-1",
                resource_type="writer",
                resource_id=1,
            )
            shared.on_usage(_usage(0.25))
            record_provider_cost(
                session,
                org_id=org_id,
                action_id="figure-1",
                resource_type="figure",
                resource_id=1,
                task="figure",
                provider="google",
                model="image",
                cost_usd=0.5,
            )
        with db_session() as session:
            org = session.get(Org, org_id)
            assert org is not None
            session.add(Project(org_id=org_id, name="Stored by the operation"))
            session.flush()
            assert _held_elsewhere(org_id)
            charge_credits(session, org, action="question", credits=3)
            isolated = SimpleNamespace(on_usage=None)
            attach_action_usage_sink(
                None,
                isolated,  # type: ignore[arg-type]
                org_id=org_id,
                action_id="chat-2",
                resource_type="writer",
                resource_id=1,
                operation_session=session,
            )
            isolated.on_usage(_usage(0.75))
            isolated.on_usage(_usage(1.0))

    _within(30, operation)

    assert [entry[1:] for entry in variants.RECORDED] == [
        (5, 0.0, 0, 0.0),
        (0, 0.25, 5, 0.0),
        (0, 0.5, 5, 0.25),
        (3, 0.0, 5, 0.75),
        (0, 0.75, 8, 0.75),
        (0, 1.0, 8, 1.5),
    ]
    with db_session() as session:
        assert sorted(session.scalars(select(LLMCallRow.cost_usd))) == [0.25, 0.75, 1.0]
        assert session.scalar(select(func.sum(CreditEventRow.credits))) == 8
    assert len(_notes(org_id)) == 6


def test_a_failing_record_stops_a_usage_event_and_keeps_none_of_its_writes(
    policies: ExtensionSite,
) -> None:
    _enable(policies, "half_record")
    org_id = _workspace()

    failed = "'half_record' failed in record: the policy broke after writing"
    with pytest.raises(ExtensionError, match=failed), db_session() as session:
        org = session.get(Org, org_id)
        assert org is not None
        session.add(Project(org_id=org_id, name="Kept only with its usage"))
        charge_credits(session, org, action="question", credits=5)
    with db_session() as session:
        org = session.get(Org, org_id)
        assert org is not None
        with pytest.raises(ExtensionError, match=failed):
            charge_credits(session, org, action="question", credits=5)
        session.add(Project(org_id=org_id, name="Committed by a caller that goes on"))

    with db_session() as session:
        assert session.scalar(select(func.count()).select_from(CreditEventRow)) == 0
        assert session.scalars(select(Project.name)).all() == ["Committed by a caller that goes on"]
    assert _notes(org_id) == []


@pytest.mark.parametrize(
    ("variant", "failed"),
    [
        ("half_record", "'half_record' failed in record: the policy broke after writing"),
        ("refused_record", "'refused_record' failed in record: "),
    ],
)
def test_paid_spend_is_written_before_a_failing_record_stops_the_operation(
    policies: ExtensionSite, variant: str, failed: str
) -> None:
    _enable(policies, variant)
    org_id = _workspace()
    isolated = SimpleNamespace(on_usage=None)
    attach_action_usage_sink(
        None,
        isolated,  # type: ignore[arg-type]
        org_id=org_id,
        action_id="chat-1",
        resource_type="writer",
        resource_id=1,
    )

    with pytest.raises(ExtensionError, match=failed):
        isolated.on_usage(_usage(0.5))
    with pytest.raises(ExtensionError, match=failed), db_session() as session:
        record_provider_cost(
            session,
            org_id=org_id,
            action_id="figure-1",
            resource_type="figure",
            resource_id=1,
            task="figure",
            provider="google",
            model="image",
            cost_usd=0.125,
        )
    with db_session() as session:
        shared = SimpleNamespace(on_usage=None)
        attach_action_usage_sink(
            session,
            shared,  # type: ignore[arg-type]
            org_id=org_id,
            action_id="chat-2",
            resource_type="writer",
            resource_id=1,
        )
        with pytest.raises(ExtensionError, match=failed):
            shared.on_usage(_usage(0.25))
        with pytest.raises(ExtensionError, match=failed):
            record_provider_cost(
                session,
                org_id=org_id,
                action_id="figure-2",
                resource_type="figure",
                resource_id=2,
                task="figure",
                provider="google",
                model="image",
                cost_usd=0.75,
            )

    with db_session() as session:
        assert sorted(session.scalars(select(LLMCallRow.cost_usd))) == [0.25, 0.5]
        assert session.scalars(select(ProviderCostRow.cost_usd)).all() == [0.75]
    assert _notes(org_id) == []


def test_a_failing_record_fails_a_metered_request_but_keeps_its_paid_call(
    policies: ExtensionSite, monkeypatch: pytest.MonkeyPatch
) -> None:
    _enable(policies, "failing_record")
    client = _client()

    _, chat = _survey_chat(client, monkeypatch)

    assert chat.status_code == 500
    with db_session() as session:
        assert session.scalar(select(func.count()).select_from(CreditEventRow)) == 0
        assert session.scalar(select(func.count()).select_from(LLMCallRow)) == 1
        assistant = select(func.count()).where(SurveyMessageRow.role == "assistant")
        assert session.scalar(assistant) == 0


def test_a_record_that_answers_a_value_stops_the_operation(policies: ExtensionSite) -> None:
    _enable(policies, "returning_record")
    org_id = _workspace()

    refused = "answered str from record, not None"
    with pytest.raises(ExtensionError, match=refused), db_session() as session:
        org = session.get(Org, org_id)
        assert org is not None
        charge_credits(session, org, action="question", credits=5)

    with db_session() as session:
        assert session.scalar(select(func.count()).select_from(CreditEventRow)) == 0


def test_a_one_time_allowance_does_not_renew(policies: ExtensionSite) -> None:
    variants = _enable(policies, "once_policy")
    now = datetime.now(UTC)
    created = now - timedelta(days=70)
    org_id = _workspace(created_at=created)
    _events(org_id, credits=300, at=now - timedelta(days=65))
    _events(org_id, credits=150, at=now - timedelta(days=1))

    with db_session() as session:
        org = session.get(Org, org_id)
        assert org is not None
        window = usage_cycle(org)
        used = credits_used_this_month(session, org_id)
        assert check_credits(session, org, 50) is variants.ONCE
        with pytest.raises(EntitlementError) as refused:
            check_credits(session, org, 51)
        summary = capacity_summary(session, org)

    assert window == (created, None)
    assert used == 450
    assert dict(refused.value.details) == {"profile": "once"}
    assert (summary["profile"], summary["resets_at"]) == ("once", None)
    assert (summary["workflow_units_limit"], summary["workflow_units_remaining"]) == (500, 50)


def test_the_community_window_would_have_renewed(policies: ExtensionSite) -> None:
    _enable(policies)
    now = datetime.now(UTC)
    org_id = _workspace(
        created_at=now - timedelta(days=70), capacity_cycle_anchor=now - timedelta(days=5)
    )
    _events(org_id, credits=300, at=now - timedelta(days=65))
    _events(org_id, credits=150, at=now - timedelta(days=1))

    with db_session() as session:
        assert credits_used_this_month(session, org_id) == 150


def test_the_extension_anchors_each_window(policies: ExtensionSite) -> None:
    variants = _enable(policies, "anchored_policy")
    org_id = _workspace(created_at=datetime(2025, 1, 31, tzinfo=UTC))
    variants.ANCHORS[org_id] = datetime(2026, 3, 20, 6, 0, tzinfo=UTC)
    now = datetime.now(UTC)
    _events(org_id, credits=40, at=now - timedelta(days=40))
    _events(org_id, credits=7, at=now - timedelta(minutes=1))

    with db_session() as session:
        org = session.get(Org, org_id)
        assert org is not None
        windows = [
            usage_cycle(org, now=datetime(2026, 7, 21, tzinfo=UTC)),
            usage_cycle(org, now=datetime(2026, 7, 19, tzinfo=UTC)),
        ]
        variants.ANCHORS[org_id] = now - timedelta(days=2)
        used = credits_used_this_month(session, org_id)
        start, end = usage_cycle(org)

    assert windows == [
        (datetime(2026, 7, 20, 6, 0, tzinfo=UTC), datetime(2026, 8, 20, 6, 0, tzinfo=UTC)),
        (datetime(2026, 6, 20, 6, 0, tzinfo=UTC), datetime(2026, 7, 20, 6, 0, tzinfo=UTC)),
    ]
    assert used == 7
    assert start == now - timedelta(days=2) and end is not None


def test_weights_follow_the_profile_and_the_name_work_stored(policies: ExtensionSite) -> None:
    variants = _enable(policies, "once_policy")

    assert question_cost(1, plan=variants.ONCE) == 30
    assert question_cost(1, plan="once") == 30
    assert question_cost(1, plan=COMMUNITY_PLAN) == 60
    assert question_settlement_cost(1, plan="once", output_chars=7200) == 14


def test_limits_are_answered_with_402_and_the_extension_fields(
    policies: ExtensionSite, monkeypatch: pytest.MonkeyPatch
) -> None:
    _enable(policies, "once_policy")
    client = _client()

    study = client.post("/voice/studies", json={"title": "Interviews", "language": "en"})
    session = client.post(
        "/interviews/live/sessions",
        json={
            "client_session_id": "desktop-session-0001",
            "title": "Research meeting",
            "language": "en",
            "consent": {"participants_notified": True, "notice_text": "Everyone agreed."},
        },
    )

    assert (study.status_code, study.json()) == (
        402,
        {
            "detail": {
                "error": "Once does not include research studio",
                "code": "feature_not_in_plan",
                "hint": "more_capacity",
                "profile": "once",
            }
        },
    )
    assert (session.status_code, session.json()) == (
        402,
        {
            "detail": {
                "code": "capability_disabled",
                "message": "Live Companion is disabled by this deployment.",
                "required_capability": "research_studio",
                "hint": "more_capacity",
                "profile": "once",
            }
        },
    )


def test_live_companion_limits_are_answered_by_the_policy(
    policies: ExtensionSite, monkeypatch: pytest.MonkeyPatch
) -> None:
    _enable(policies, "metered_policy")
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

    def refuse(*_args: Any, **_kwargs: Any) -> None:
        raise EntitlementError(
            "Internal text.", code="capacity_exhausted", details={"profile": "x"}
        )

    monkeypatch.setattr(livemod, "check_can_ask", refuse)
    appended = client.post(
        f"/interviews/live/sessions/{session_id}/segments",
        json={
            "segments": [
                {
                    "client_event_id": "segment-0001",
                    "channel": "microphone",
                    "speaker": "Alex",
                    "start_ms": 0,
                    "end_ms": 1000,
                    "text": "Terraform manages infrastructure as code.",
                    "is_final": True,
                }
            ]
        },
    )
    assert appended.status_code == 200, appended.text
    ask = client.post(
        f"/interviews/live/sessions/{session_id}/ask",
        json={"client_request_id": "limit-0000000001", "question": "Summarize it."},
    )

    assert (ask.status_code, ask.json()) == (
        402,
        {
            "detail": {
                "code": "capacity_exhausted",
                "message": "Live answer cannot start right now.",
                "hint": "more_capacity",
                "profile": "x",
            }
        },
    )


@pytest.mark.parametrize(
    ("variant", "logged"),
    [
        ("failing_limit", "could not answer a limit (RuntimeError)"),
        ("successful_limit", "answered a limit with tuple"),
        ("opaque_limit", "answered a limit with tuple"),
        ("mutating_limit", "could not answer a limit (TypeError)"),
    ],
)
def test_a_limit_answer_that_fails_gives_the_community_answer(
    policies: ExtensionSite, caplog: pytest.LogCaptureFixture, variant: str, logged: str
) -> None:
    _enable(policies, variant)
    error = EntitlementError("secret detail", code="capacity_exhausted")
    community = {"error": "Community: a limit.", "code": "x"}

    with caplog.at_level(logging.ERROR, logger="sixsentences_server.core.usage_policy"):
        answer = limit_answer(error, 429, community)

    assert answer == (429, {"error": "Community: a limit.", "code": "x"})
    assert community == {"error": "Community: a limit.", "code": "x"}
    assert [record.getMessage() for record in caplog.records] == [
        f"the usage policy of extension {variant!r} {logged}; the community answer goes out"
    ]
    assert "secret detail" not in caplog.text and "broken" not in caplog.text


def test_a_limit_may_be_answered_with_the_detail_it_was_given(policies: ExtensionSite) -> None:
    _enable(policies, "returned_limit")
    error = EntitlementError("Out of capacity.", code="capacity_exhausted")

    answer = limit_answer(error, 429, {"error": "Out of capacity.", "code": "capacity_exhausted"})

    assert answer == (402, {"error": "Out of capacity.", "code": "capacity_exhausted"})


def test_an_action_cost_limit_names_the_profile(policies: ExtensionSite) -> None:
    _enable(policies, "metered_policy")
    org_id = _workspace()

    with pytest.raises(EntitlementError) as refused, db_session() as session:
        org = session.get(Org, org_id)
        assert org is not None
        action = begin_ai_action(
            session, org, action="question", resource_type="run", resource_id=1
        )
        check_action_cost(session, action.action_id, 1000.0)

    assert (refused.value.code, dict(refused.value.details)) == (
        "action_capacity_limit",
        {"profile": "metered"},
    )


@pytest.mark.parametrize(
    ("variant", "message"),
    [
        ("failing_profile", "'failing_profile' failed in profile: the policy is broken"),
        ("vague_profile", "'vague_profile' answered dict from profile, not Plan"),
        ("backwards_window", "'backwards_window' gave a window that ends at 2000-01-01"),
        ("vague_allowance", "'vague_allowance' answered tuple from allowance, not Allowance"),
        ("negative_allowance", "'negative_allowance' failed in allowance: extra units are a"),
    ],
)
def test_a_policy_that_fails_stops_the_metered_operation(
    policies: ExtensionSite, variant: str, message: str
) -> None:
    _enable(policies, variant)
    org_id = _workspace()

    with pytest.raises(ExtensionError, match=message), db_session() as session:
        org = session.get(Org, org_id)
        assert org is not None
        check_credits(session, org, 1)
        credits_used_this_month(session, org_id)
        begin_ai_action(session, org, action="question", resource_type="run", resource_id=1)

    with db_session() as session:
        assert session.scalar(select(func.count()).select_from(CreditEventRow)) == 0


def test_a_failing_policy_fails_a_request_instead_of_guessing(
    policies: ExtensionSite,
) -> None:
    _enable(policies, "failing_profile")
    client = _client()

    estimate = client.post("/usage/estimate", json={"mode": "search"})

    assert estimate.status_code == 500


@pytest.mark.parametrize(
    ("names", "message"),
    [
        (("not_a_policy",), "provides object as its usage policy, which lacks methods"),
        (("async_policy",), "sets usage_policy.profile to an async or generator function"),
        (
            ("neutral_policy", "second_policy"),
            "extensions 'neutral_policy', 'second_policy' all provide the usage policy",
        ),
    ],
)
def test_a_policy_of_the_wrong_shape_stops_loading(
    policies: ExtensionSite, names: tuple[str, ...], message: str
) -> None:
    policies.enable(*names)

    with pytest.raises(ExtensionError, match=message):
        extensions.loaded()


def test_an_allowance_refuses_values_the_ledger_cannot_use() -> None:
    assert Allowance(None, 0.0) == Allowance(None, 0.0, 0, 0.0)
    for arguments in (
        (-1, 1.0),
        (True, 1.0),
        (1.5, 1.0),
        (None, -0.5),
        (None, float("nan")),
        (None, float("inf")),
        (None, 1.0, -1),
        (None, 1.0, 0, -1.0),
        (None, "1"),
    ):
        with pytest.raises(ValueError):
            Allowance(*arguments)


def test_the_sample_policy_leaves_community_workspaces_as_they_are(
    policies: ExtensionSite,
) -> None:
    _enable(policies, "sample")
    org_id = _workspace(created_at=datetime(2026, 1, 31, 10, 0, tzinfo=UTC))
    now = datetime(2026, 3, 1, tzinfo=UTC)

    with db_session() as session:
        org = session.get(Org, org_id)
        assert org is not None
        assert plan_for_org(org) is COMMUNITY_PLAN
        assert usage_cycle(org, now=now) == CommunityUsagePolicy().window(org, now)
        assert capacity_budget_for_org(org) is None
    limit = EntitlementError(
        "Community: x", code="resource_limit", details={"profile": "community"}
    )
    answer = _http_402(limit)

    assert (answer.status_code, answer.detail) == (
        429,
        {"error": "Community: x", "code": "resource_limit"},
    )


def test_the_sample_starter_profile_is_used_once_and_answers_with_402(
    policies: ExtensionSite,
) -> None:
    _enable(policies, "sample")
    from sample_extension.usage import STARTER

    created = datetime.now(UTC) - timedelta(days=60)
    org_id = _workspace(plan="sample_starter", created_at=created)
    _events(org_id, credits=990, at=created + timedelta(days=1))

    with db_session() as session:
        org = session.get(Org, org_id)
        assert org is not None
        assert plan_for_org(org) is STARTER
        assert usage_cycle(org) == (created, None)
        assert check_credits(session, org, 10) is STARTER
        with pytest.raises(EntitlementError) as refused:
            check_credits(session, org, 11)
    answer = _http_402(refused.value)

    assert question_cost(1, plan=STARTER) == 30
    assert (answer.status_code, answer.detail) == (
        402,
        {
            "error": "Starter: the operator-defined workflow capacity is exhausted.",
            "code": "capacity_exhausted",
            "hint": "sample_extra_capacity",
        },
    )


def test_the_sample_extra_capacity_is_used_up_beyond_the_window(policies: ExtensionSite) -> None:
    _enable(policies, "sample")
    from sample_extension.models import allowances
    from sample_extension.usage import STARTER

    org_id = _workspace(plan="sample_starter")
    with db_session() as session:
        session.execute(
            insert(allowances).values(org_id=org_id, extra_units=500, extra_spend_usd=2.0)
        )
    with db_session() as session:
        org = session.get(Org, org_id)
        assert org is not None
        assert check_credits(session, org, 1500) is STARTER
        charge_credits(session, org, action="question", credits=1200)
        record_provider_cost(
            session,
            org_id=org_id,
            action_id="figure-1",
            resource_type="figure",
            resource_id=1,
            task="figure",
            provider="google",
            model="image",
            cost_usd=1.5,
        )

    with db_session() as session:
        org = session.get(Org, org_id)
        assert org is not None
        row = session.execute(select(allowances)).one()
        assert (row.extra_units, row.extra_spend_usd) == (300, 1.5)
        assert ai_cost_remaining_for_org(session, org) == 1.5
        assert check_credits(session, org, 300) is STARTER
        with pytest.raises(EntitlementError):
            check_credits(session, org, 301)


def test_the_sample_exports_and_erases_its_capacity_rows(policies: ExtensionSite) -> None:
    _enable(policies, "sample")
    from sample_extension.models import allowances

    client = _client()
    org_id = int(client.get("/auth/me").json()["org_id"])
    with db_session() as session:
        session.execute(
            insert(allowances).values(org_id=org_id, extra_units=40, extra_spend_usd=0.5)
        )

    exported = client.post("/auth/account/export", json={"password": PASSWORD})
    archive = zipfile.ZipFile(io.BytesIO(exported.content))
    deleted = client.request("DELETE", "/auth/account", json={"password": PASSWORD})

    assert exported.status_code == 200
    assert json.loads(archive.read("data/sample_allowances.json")) == [
        {"org_id": org_id, "extra_units": 40, "extra_spend_usd": 0.5}
    ]
    assert deleted.status_code == 200, deleted.text
    with db_session() as session:
        assert session.scalar(select(func.count()).select_from(allowances)) == 0
