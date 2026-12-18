"""Live ask receipts: economic action ids, failure and the queue's terminal guard."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from sixsentences_server.core.db import LiveCompanionAskRow
from sixsentences_server.core.entitlements import finish_ai_action
from sixsentences_server.interviews.companion.records import (
    _lock_live_ask,
    _lock_live_session,
    _sha256,
)


def _live_ask_action_id(session_id: str, client_request_id: str) -> str:
    """Return one bounded, deterministic economic id for an ask replay."""

    candidate = f"live-ask:{session_id}:{client_request_id}"
    if len(candidate) <= 64:
        return candidate
    return f"live-ask:{_sha256(f'{session_id}:{client_request_id}')[:48]}"


def _live_brainstorm_action_id(session_id: str, client_request_id: str) -> str:
    """One economic identity per explicit request, across transport retries."""

    return f"live-brainstorm:{_sha256(f'{session_id}:{client_request_id}:v1')[:45]}"


def _fail_live_ask(
    session: Session,
    row: LiveCompanionAskRow,
    *,
    code: str,
    message: str,
    reservation_status: str,
) -> None:
    if row.status != "pending":
        return
    row.status = "failed"
    row.answer = ""
    row.result = {}
    row.error_code = code
    row.error = message
    finish_ai_action(session, row.action_id, status=reservation_status)


def terminalize_live_companion_ask(session: Session, ask_id: int) -> None:
    """Queue guard: expose a safe terminal receipt after the final retry."""

    identity = session.execute(
        select(
            LiveCompanionAskRow.session_id,
            LiveCompanionAskRow.status,
        ).where(LiveCompanionAskRow.id == ask_id)
    ).one_or_none()
    if identity is None or identity.status != "pending":
        return
    _lock_live_session(session, int(identity.session_id))
    row = _lock_live_ask(session, ask_id)
    if row is None:
        return
    is_brainstorm = row.kind == "brainstorm"
    _fail_live_ask(
        session,
        row,
        code=("brainstorm_unavailable" if is_brainstorm else "answer_unavailable"),
        message=(
            "The brainstorm could not be structured. Try structuring it again."
            if is_brainstorm
            else "The live answer could not be generated. Try a new question."
        ),
        reservation_status="failed",
    )
