"""Timestamps, hashes, canonical JSON, write transactions and row locks of companion records."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sixsentences_server.core.db import (
    BrainstormProjectDocumentRow,
    BrainstormProjectSynthesisRow,
    LiveCompanionAskRow,
    LiveCompanionSessionRow,
)


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).isoformat()


def _begin_write(session: Session) -> None:
    if session.get_bind().dialect.name == "sqlite":
        session.connection().exec_driver_sql("BEGIN IMMEDIATE")


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _lock_live_ask(session: Session, ask_id: int) -> LiveCompanionAskRow | None:
    statement = select(LiveCompanionAskRow).where(LiveCompanionAskRow.id == ask_id)
    if session.get_bind().dialect.name != "sqlite":
        statement = statement.with_for_update()
    return session.scalar(statement)


def _lock_live_session(
    session: Session,
    session_id: int,
) -> LiveCompanionSessionRow | None:
    statement = select(LiveCompanionSessionRow).where(LiveCompanionSessionRow.id == session_id)
    if session.get_bind().dialect.name != "sqlite":
        statement = statement.with_for_update()
    return session.scalar(statement)


def _lock_project_document(
    session: Session,
    document_id: int,
) -> BrainstormProjectDocumentRow | None:
    statement = select(BrainstormProjectDocumentRow).where(
        BrainstormProjectDocumentRow.id == document_id
    )
    if session.get_bind().dialect.name != "sqlite":
        statement = statement.with_for_update()
    return session.scalar(statement)


def _lock_project_synthesis(
    session: Session,
    synthesis_id: int,
) -> BrainstormProjectSynthesisRow | None:
    statement = select(BrainstormProjectSynthesisRow).where(
        BrainstormProjectSynthesisRow.id == synthesis_id
    )
    if session.get_bind().dialect.name != "sqlite":
        statement = statement.with_for_update()
    return session.scalar(statement)
