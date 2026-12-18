"""Session events and the ending of stale sessions."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from sixsentences_server.core.auth import AuthContext
from sixsentences_server.core.db import LiveCompanionEventRow, LiveCompanionSessionRow
from sixsentences_server.interviews.companion.limits import STALE_SESSION_GRACE


def _append_event(
    session: Session,
    row: LiveCompanionSessionRow,
    event_type: Literal["segment", "ask", "brainstorm", "session"],
    payload: dict[str, Any],
) -> int:
    row.last_event_sequence += 1
    sequence = row.last_event_sequence
    session.add(
        LiveCompanionEventRow(
            org_id=row.org_id,
            user_id=row.user_id,
            session_id=row.id,
            sequence=sequence,
            event_type=event_type,
            payload=payload,
        )
    )
    return sequence


def _reap_stale_sessions(
    session: Session,
    ctx: AuthContext,
    *,
    now: datetime,
) -> None:
    statement = select(LiveCompanionSessionRow).where(
        LiveCompanionSessionRow.org_id == ctx.org_id,
        LiveCompanionSessionRow.user_id == ctx.user_id,
        LiveCompanionSessionRow.status == "recording",
    )
    if session.get_bind().dialect.name != "sqlite":
        statement = statement.with_for_update()
    for row in session.scalars(statement).all():
        started = row.started_at or row.created_at
        if started.tzinfo is None:
            started = started.replace(tzinfo=UTC)
        deadline = started + timedelta(milliseconds=row.max_duration_ms) + STALE_SESSION_GRACE
        if now <= deadline:
            continue
        row.status = "failed"
        row.ended_at = now
        row.failure_reason = "Session exceeded its maximum duration and was closed safely."
        row.revision += 1
        _append_event(
            session,
            row,
            "session",
            {"status": "failed", "reason": "maximum_duration_exceeded"},
        )
