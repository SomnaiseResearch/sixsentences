"""The usage policy of the sample extension: a starter profile used once, and extra capacity.

A workspace whose ``plan`` is ``sample_starter`` gets the starter profile: fewer
capabilities, lighter weights, an allowance that never renews and the locked
models kept locked, and its limits are answered with HTTP 402 and a hint. Any
workspace may hold extra units and spend in ``sample_allowances``, which the
policy uses up as the ledger records work beyond the window's own allowance.
Every other workspace keeps the community policy.
"""

from collections.abc import Mapping
from datetime import datetime
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from sixsentences_server.extension_api import (
    Allowance,
    AuthContext,
    Capability,
    CapacityProfile,
    CommunityUsagePolicy,
    EntitlementError,
    ModelAccess,
    Org,
    Plan,
    window_spend_usd,
    window_units_used,
)

from .models import allowances

STARTER = Plan(
    tier="sample_starter",
    name="Starter",
    monthly_credits=1_000,
    monthly_ai_cost_usd=1.0,
    max_ai_cost_per_action_usd=0.5,
    capabilities=(Capability.CORE_WORKSPACE, Capability.BASIC_REVIEW, Capability.DISCOVERY_PACK),
)
STARTER_WEIGHTS = CapacityProfile(
    question=30,
    search=300,
    screening_batch=5,
    figure=175,
    extraction_work=6,
    interview_minute=3,
    interview_live_minute=125,
)


class SampleUsagePolicy(CommunityUsagePolicy):
    """The starter profile, extra capacity and 402 answers; the community policy otherwise."""

    def profile(self, org: Org) -> Plan:
        return STARTER if org.plan == STARTER.tier else super().profile(org)

    def weights(self, profile: Plan | str) -> CapacityProfile:
        name = profile if isinstance(profile, str) else str(profile.tier)
        return STARTER_WEIGHTS if name == STARTER.tier else super().weights(profile)

    def window(self, org: Org, now: datetime) -> tuple[datetime, datetime | None]:
        if org.plan == STARTER.tier:
            return (org.created_at, None)
        return super().window(org, now)

    def allowance(self, session: Session, org: Org, profile: Plan) -> Allowance:
        included = super().allowance(session, org, profile)
        extra = session.execute(
            select(allowances.c.extra_units, allowances.c.extra_spend_usd).where(
                allowances.c.org_id == org.id
            )
        ).first()
        if extra is None:
            return included
        return Allowance(
            included.included_units,
            included.included_spend_usd,
            extra.extra_units,
            extra.extra_spend_usd,
        )

    def record(
        self, session: Session, org_id: int, *, units: int = 0, spend_usd: float = 0.0
    ) -> None:
        """Take what goes beyond the window's own allowance out of the extra capacity."""
        org = session.get(Org, org_id)
        extra = session.execute(
            select(allowances.c.extra_units, allowances.c.extra_spend_usd)
            .where(allowances.c.org_id == org_id)
            .with_for_update()
        ).first()
        if org is None or extra is None:
            return
        included = super().allowance(session, org, self.profile(org))
        beyond_units = 0
        if units and included.included_units is not None:
            beyond_units = int(
                _beyond(window_units_used(session, org_id), units, included.included_units)
            )
        beyond_spend = 0.0
        if spend_usd:
            spent = window_spend_usd(session, org_id)
            beyond_spend = _beyond(spent, spend_usd, included.included_spend_usd)
        if beyond_units or beyond_spend:
            session.execute(
                update(allowances)
                .where(allowances.c.org_id == org_id)
                .values(
                    extra_units=max(0, extra.extra_units - beyond_units),
                    extra_spend_usd=max(0.0, extra.extra_spend_usd - beyond_spend),
                )
            )

    def limit_response(
        self, error: EntitlementError, status: int, detail: Mapping[str, Any]
    ) -> tuple[int, Mapping[str, Any]]:
        if error.details.get("profile") != STARTER.tier:
            return super().limit_response(error, status, detail)
        return (402, {**detail, "hint": "sample_extra_capacity"})


def model_access(session: Session, ctx: AuthContext) -> ModelAccess:
    """Starter workspaces keep the locked models locked; every other one may use them all."""
    org = session.get(Org, ctx.org_id)
    if org is not None and org.plan == STARTER.tier:
        return ModelAccess(unlocked=False, scope=STARTER.tier)
    return ModelAccess(unlocked=True, scope="community")


def _beyond(before: float, amount: float, included: float) -> float:
    """How much of ``amount`` goes beyond ``included`` once ``before`` was used."""
    return max(0, before + amount - included) - max(0, before - included)
