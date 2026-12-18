"""Request checks: device labels and keys, plan, project and session ownership, conflicts."""

from __future__ import annotations

import unicodedata

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from sixsentences_server.core.auth import AuthContext
from sixsentences_server.core.db import AuthToken, LiveCompanionSessionRow, Org, Project
from sixsentences_server.core.entitlements import EntitlementError, plan_for_org
from sixsentences_server.core.plans import Capability, Plan
from sixsentences_server.core.usage_policy import limit_answer


def _device_name(value: str | None) -> str | None:
    """Normalize a user-facing label while discarding controls and bidi marks."""

    if value is None:
        return None
    normalized = unicodedata.normalize("NFKC", value)
    visible = "".join(
        " " if character.isspace() or unicodedata.category(character).startswith("C") else character
        for character in normalized
    )
    cleaned = " ".join(visible.split()).strip()
    return cleaned[:120] or None


def _is_companion_key(row: AuthToken) -> bool:
    scopes = list(row.scopes or [])
    return len(scopes) == 2 and set(scopes) == {"companion:read", "companion:write"}


def _project(session: Session, ctx: AuthContext, project_id: int | None) -> Project | None:
    if project_id is None:
        return None
    row = session.get(Project, project_id)
    if row is None or row.org_id != ctx.org_id:
        raise HTTPException(404, "project not found")
    return row


def _companion_plan(
    session: Session,
    ctx: AuthContext,
    *,
    required: bool,
) -> Plan:
    org = session.get(Org, ctx.org_id)
    assert org is not None
    plan = plan_for_org(org)
    if required and not plan.includes(Capability.RESEARCH_STUDIO):
        message = "Live Companion is disabled by this deployment."
        capability = Capability.RESEARCH_STUDIO.value
        limit = EntitlementError(
            message,
            code="capability_disabled",
            details={"profile": str(plan.tier), "capability": capability},
        )
        raise HTTPException(
            *limit_answer(
                limit,
                403,
                {
                    "code": "capability_disabled",
                    "message": message,
                    "required_capability": capability,
                },
            )
        )
    return plan


def _owned_session(
    session: Session,
    ctx: AuthContext,
    public_id: str,
    *,
    for_update: bool = False,
) -> LiveCompanionSessionRow:
    statement = select(LiveCompanionSessionRow).where(
        LiveCompanionSessionRow.public_id == public_id,
        LiveCompanionSessionRow.org_id == ctx.org_id,
        LiveCompanionSessionRow.user_id == ctx.user_id,
    )
    if for_update and session.get_bind().dialect.name != "sqlite":
        statement = statement.with_for_update()
    row = session.scalar(statement)
    if row is None:
        raise HTTPException(404, "live companion session not found")
    return row


def _live_conflict(code: str, message: str) -> HTTPException:
    return HTTPException(409, {"code": code, "message": message})
