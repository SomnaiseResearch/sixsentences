"""Usage policies for the policy tests: each changes one decision or fails in one way."""

from collections.abc import Mapping
from datetime import datetime
from types import SimpleNamespace
from typing import Any

from sqlalchemy import insert, select
from sqlalchemy.orm import Session

from sixsentences_server.extension_api import (
    Allowance,
    Capability,
    CapacityProfile,
    CommunityUsagePolicy,
    EntitlementError,
    Extension,
    Org,
    Plan,
    window_spend_usd,
    window_units_used,
)

from .models import allowances, notes

METERED = Plan(tier="metered", name="Metered", monthly_credits=50, monthly_ai_cost_usd=2.0)
ONCE = Plan(
    tier="once",
    name="Once",
    monthly_credits=500,
    monthly_ai_cost_usd=1.0,
    capabilities=(Capability.CORE_WORKSPACE, Capability.BASIC_REVIEW),
)
ONCE_WEIGHTS = CapacityProfile(question=30, search=300, figure=175)
EXTRA: dict[int, list[Any]] = {}
ANCHORS: dict[int, datetime] = {}
RECORDED: list[tuple[int, int, float, int, float]] = []


def _payable(
    error: EntitlementError, status: int, detail: Mapping[str, Any]
) -> tuple[int, Mapping[str, Any]]:
    """HTTP 402 with the community detail and a hint of the extension's own."""
    return (402, {**detail, "hint": "more_capacity", "profile": error.details.get("profile")})


class _Neutral(CommunityUsagePolicy):
    """Changes nothing."""


class MeteredPolicy(CommunityUsagePolicy):
    """50 units and 2 USD a window, plus what ``EXTRA`` grants, used up as it is recorded.

    Every record is kept in ``RECORDED`` with the window's units and spend at that
    moment, and written as a note in the transaction it receives.
    """

    def profile(self, org: Org) -> Plan:
        return METERED

    def allowance(self, session: Session, org: Org, profile: Plan) -> Allowance:
        units, spend = EXTRA.get(org.id, (0, 0.0))
        included = super().allowance(session, org, profile)
        return Allowance(included.included_units, included.included_spend_usd, units, spend)

    def record(
        self, session: Session, org_id: int, *, units: int = 0, spend_usd: float = 0.0
    ) -> None:
        used, spent = window_units_used(session, org_id), window_spend_usd(session, org_id)
        RECORDED.append((org_id, units, spend_usd, used, spent))
        session.execute(insert(notes).values(org_id=org_id, body=f"recorded {units} {spend_usd}"))
        grant = EXTRA.get(org_id)
        if grant is not None:
            grant[0] = max(0, grant[0] - (max(0, used + units - 50) - max(0, used - 50)))
            beyond = max(0.0, spent + spend_usd - 2.0) - max(0.0, spent - 2.0)
            grant[1] = max(0.0, grant[1] - beyond)

    limit_response = staticmethod(_payable)


class SerializedPolicy(MeteredPolicy):
    """Records like ``MeteredPolicy``, serialized on the workspace and its allowance row.

    It locks the workspace row with ``FOR NO KEY UPDATE`` and its own row with
    ``FOR UPDATE``, both with NOWAIT, so a record made outside the operation that
    already holds them fails at once instead of waiting.
    """

    def record(
        self, session: Session, org_id: int, *, units: int = 0, spend_usd: float = 0.0
    ) -> None:
        session.execute(
            select(Org.id).where(Org.id == org_id).with_for_update(key_share=True, nowait=True)
        )
        session.execute(
            select(allowances.c.org_id)
            .where(allowances.c.org_id == org_id)
            .with_for_update(nowait=True)
        )
        super().record(session, org_id, units=units, spend_usd=spend_usd)


class OncePolicy(CommunityUsagePolicy):
    """A starter profile whose allowance never renews, answering limits with HTTP 402."""

    def profile(self, org: Org) -> Plan:
        return ONCE

    def weights(self, profile: Plan | str) -> CapacityProfile:
        name = profile if isinstance(profile, str) else str(profile.tier)
        return ONCE_WEIGHTS if name == ONCE.tier else super().weights(profile)

    def window(self, org: Org, now: datetime) -> tuple[datetime, datetime | None]:
        return (org.created_at, None)

    limit_response = staticmethod(_payable)


class AnchoredPolicy(CommunityUsagePolicy):
    """A monthly window anchored on the date ``ANCHORS`` keeps for the workspace."""

    def window(self, org: Org, now: datetime) -> tuple[datetime, datetime | None]:
        anchored = SimpleNamespace(capacity_cycle_anchor=ANCHORS[org.id], created_at=org.created_at)
        return super().window(anchored, now)  # type: ignore[arg-type]


def _broken(*_: object, **__: object) -> Any:
    raise RuntimeError("the policy is broken")


def neutral_policy() -> Extension:
    """Provides a policy that keeps every community decision."""
    return Extension(name="neutral_policy", usage_policy=_Neutral())


def second_policy() -> Extension:
    """Provides a second policy beside another extension's."""
    return Extension(name="second_policy", usage_policy=_Neutral())


def metered_policy() -> Extension:
    """Meters units and spend with extra allowance and answers limits with 402."""
    return Extension(name="metered_policy", usage_policy=MeteredPolicy())


def serialized_policy() -> Extension:
    """Serializes its records on a row of its own."""
    return Extension(name="serialized_policy", usage_policy=SerializedPolicy())


def once_policy() -> Extension:
    """Gives every workspace a starter allowance that never renews."""
    return Extension(name="once_policy", usage_policy=OncePolicy())


def anchored_policy() -> Extension:
    """Anchors every workspace's window on a date of the extension's choice."""
    return Extension(name="anchored_policy", usage_policy=AnchoredPolicy())


class _FailingRecord(CommunityUsagePolicy):
    record = staticmethod(_broken)  # type: ignore[assignment]


class _ReturningRecord(CommunityUsagePolicy):
    def record(
        self, session: Session, org_id: int, *, units: int = 0, spend_usd: float = 0.0
    ) -> Any:
        return "recorded"


class _HalfRecord(CommunityUsagePolicy):
    def record(
        self, session: Session, org_id: int, *, units: int = 0, spend_usd: float = 0.0
    ) -> None:
        session.execute(insert(notes).values(org_id=org_id, body=f"half {units} {spend_usd}"))
        raise RuntimeError("the policy broke after writing")


class _RefusedRecord(CommunityUsagePolicy):
    def record(
        self, session: Session, org_id: int, *, units: int = 0, spend_usd: float = 0.0
    ) -> None:
        session.execute(insert(notes).values(org_id=org_id, body=None))


class _FailingProfile(CommunityUsagePolicy):
    profile = staticmethod(_broken)  # type: ignore[assignment]


class _VagueProfile(CommunityUsagePolicy):
    def profile(self, org: Org) -> Any:
        return {"tier": "community"}


class _BackwardsWindow(CommunityUsagePolicy):
    def window(self, org: Org, now: datetime) -> tuple[datetime, datetime | None]:
        return (now, datetime(2000, 1, 1))


class _VagueAllowance(CommunityUsagePolicy):
    def allowance(self, session: Session, org: Org, profile: Plan) -> Any:
        return (100, 1.0)


class _NegativeAllowance(CommunityUsagePolicy):
    def allowance(self, session: Session, org: Org, profile: Plan) -> Allowance:
        return Allowance(None, 1.0, extra_units=-1)


class _FailingLimit(CommunityUsagePolicy):
    limit_response = staticmethod(_broken)  # type: ignore[assignment]


class _SuccessfulLimit(CommunityUsagePolicy):
    def limit_response(
        self, error: EntitlementError, status: int, detail: Mapping[str, Any]
    ) -> tuple[int, Mapping[str, Any]]:
        return (200, {"ok": True})


class _OpaqueLimit(CommunityUsagePolicy):
    def limit_response(
        self, error: EntitlementError, status: int, detail: Mapping[str, Any]
    ) -> tuple[int, Mapping[str, Any]]:
        return (402, {"at": datetime(2026, 1, 1)})


class _MutatingLimit(CommunityUsagePolicy):
    def limit_response(
        self, error: EntitlementError, status: int, detail: Mapping[str, Any]
    ) -> tuple[int, Mapping[str, Any]]:
        detail["code"] = "changed"  # type: ignore[index]
        raise RuntimeError("the policy gave up")


class _ReturnedLimit(CommunityUsagePolicy):
    def limit_response(
        self, error: EntitlementError, status: int, detail: Mapping[str, Any]
    ) -> tuple[int, Mapping[str, Any]]:
        return (402, detail)


class _AwaitedProfile(CommunityUsagePolicy):
    async def profile(self, org: Org) -> Plan:  # type: ignore[override]
        return ONCE


def failing_record() -> Extension:
    """Cannot record usage."""
    return Extension(name="failing_record", usage_policy=_FailingRecord())


def returning_record() -> Extension:
    """Answers a record with a value instead of None."""
    return Extension(name="returning_record", usage_policy=_ReturningRecord())


def half_record() -> Extension:
    """Writes a note, then cannot record usage."""
    return Extension(name="half_record", usage_policy=_HalfRecord())


def refused_record() -> Extension:
    """Records usage with a row the database refuses."""
    return Extension(name="refused_record", usage_policy=_RefusedRecord())


def mutating_limit() -> Extension:
    """Changes the community answer to a limit, then gives up."""
    return Extension(name="mutating_limit", usage_policy=_MutatingLimit())


def returned_limit() -> Extension:
    """Answers a limit with 402 and the community detail it received."""
    return Extension(name="returned_limit", usage_policy=_ReturnedLimit())


def failing_profile() -> Extension:
    """Cannot name a workspace's profile."""
    return Extension(name="failing_profile", usage_policy=_FailingProfile())


def vague_profile() -> Extension:
    """Answers a profile with a mapping instead of a Plan."""
    return Extension(name="vague_profile", usage_policy=_VagueProfile())


def backwards_window() -> Extension:
    """Gives a window that ends before it starts."""
    return Extension(name="backwards_window", usage_policy=_BackwardsWindow())


def vague_allowance() -> Extension:
    """Answers an allowance with a tuple."""
    return Extension(name="vague_allowance", usage_policy=_VagueAllowance())


def negative_allowance() -> Extension:
    """Builds an allowance with negative extra units."""
    return Extension(name="negative_allowance", usage_policy=_NegativeAllowance())


def failing_limit() -> Extension:
    """Cannot answer a limit."""
    return Extension(name="failing_limit", usage_policy=_FailingLimit())


def successful_limit() -> Extension:
    """Answers a limit with a success status."""
    return Extension(name="successful_limit", usage_policy=_SuccessfulLimit())


def opaque_limit() -> Extension:
    """Answers a limit with a value that is not JSON."""
    return Extension(name="opaque_limit", usage_policy=_OpaqueLimit())


def not_a_policy() -> Extension:
    """Provides an object without the methods of a usage policy."""
    return Extension(name="not_a_policy", usage_policy=object())  # type: ignore[arg-type]


def async_policy() -> Extension:
    """Provides a policy whose profile is a coroutine function."""
    return Extension(name="async_policy", usage_policy=_AwaitedProfile())
