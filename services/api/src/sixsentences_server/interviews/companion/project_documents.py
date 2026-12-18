"""Freshness of project brainstorm documents when grounded sessions change."""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sixsentences_server.core.db import (
    BrainstormProjectDocumentRow,
    LiveCompanionAskRow,
    LiveCompanionSessionRow,
    Project,
    db_session,
)
from sixsentences_server.interviews.companion.records import _begin_write, _lock_live_session


def _mark_project_brainstorm_source_available(ask_id: int) -> None:
    """Mark a synthesized document stale after a newly grounded session completes.

    This runs after the individual receipt commits so it can follow the global
    Project -> Document -> Session lock order. Freshness is metadata and must
    not advance the content revision or invalidate an already-frozen synthesis.
    """

    with db_session() as session:
        _begin_write(session)
        identity = session.execute(
            select(
                LiveCompanionAskRow.session_id,
                LiveCompanionAskRow.org_id,
                LiveCompanionAskRow.user_id,
                LiveCompanionAskRow.public_id,
                LiveCompanionAskRow.context_through_sequence,
            ).where(
                LiveCompanionAskRow.id == ask_id,
                LiveCompanionAskRow.kind == "brainstorm",
                LiveCompanionAskRow.status == "completed",
            )
        ).one_or_none()
        if identity is None:
            return
        source = session.get(LiveCompanionSessionRow, int(identity.session_id))
        if (
            source is None
            or source.project_id is None
            or source.purpose != "brainstorm"
            or source.status != "completed"
            or source.org_id != int(identity.org_id)
            or source.user_id != int(identity.user_id)
        ):
            return
        project_id = int(source.project_id)
        project_statement = select(Project).where(
            Project.id == project_id,
            Project.org_id == int(identity.org_id),
        )
        if session.get_bind().dialect.name != "sqlite":
            project_statement = project_statement.with_for_update()
        if session.scalar(project_statement) is None:
            return
        document_statement = select(BrainstormProjectDocumentRow).where(
            BrainstormProjectDocumentRow.org_id == int(identity.org_id),
            BrainstormProjectDocumentRow.user_id == int(identity.user_id),
            BrainstormProjectDocumentRow.project_id == project_id,
        )
        if session.get_bind().dialect.name != "sqlite":
            document_statement = document_statement.with_for_update()
        document = session.scalar(document_statement)
        if document is None or not document.result:
            return
        locked_source = _lock_live_session(session, int(identity.session_id))
        if (
            locked_source is None
            or locked_source.project_id != project_id
            or locked_source.status != "completed"
            or locked_source.purpose != "brainstorm"
        ):
            return
        _reconcile_project_document_freshness(session, document)


def _project_has_new_grounded_sources(
    session: Session,
    *,
    document: BrainstormProjectDocumentRow,
    frozen_sources: list[dict[str, Any]],
    excluded_session_row_ids: set[int] | None = None,
) -> bool:
    excluded = excluded_session_row_ids or set()
    frozen_sources = [
        item for item in frozen_sources if int(item.get("session_row_id") or 0) not in excluded
    ]
    selected_session_row_ids = [int(item["session_row_id"]) for item in frozen_sources]
    for item in frozen_sources:
        newer_version = session.scalar(
            select(LiveCompanionAskRow.id)
            .where(
                LiveCompanionAskRow.session_id == int(item["session_row_id"]),
                LiveCompanionAskRow.org_id == document.org_id,
                LiveCompanionAskRow.user_id == document.user_id,
                LiveCompanionAskRow.kind == "brainstorm",
                LiveCompanionAskRow.status == "completed",
                (
                    LiveCompanionAskRow.context_through_sequence
                    > int(item["context_through_sequence"])
                )
                | (
                    (
                        LiveCompanionAskRow.context_through_sequence
                        == int(item["context_through_sequence"])
                    )
                    & (LiveCompanionAskRow.id > int(item["brainstorm_row_id"]))
                ),
            )
            .limit(1)
        )
        if newer_version is not None:
            return True
    completed_receipt = select(LiveCompanionAskRow.id).where(
        LiveCompanionAskRow.session_id == LiveCompanionSessionRow.id,
        LiveCompanionAskRow.org_id == document.org_id,
        LiveCompanionAskRow.user_id == document.user_id,
        LiveCompanionAskRow.kind == "brainstorm",
        LiveCompanionAskRow.status == "completed",
    )
    statement = select(LiveCompanionSessionRow.id).where(
        LiveCompanionSessionRow.org_id == document.org_id,
        LiveCompanionSessionRow.user_id == document.user_id,
        LiveCompanionSessionRow.project_id == document.project_id,
        LiveCompanionSessionRow.purpose == "brainstorm",
        LiveCompanionSessionRow.status == "completed",
        LiveCompanionSessionRow.id.not_in(selected_session_row_ids),
        LiveCompanionSessionRow.id.not_in(excluded),
        completed_receipt.exists(),
    )
    return session.scalar(statement.limit(1)) is not None


def _reconcile_project_document_freshness(
    session: Session,
    document: BrainstormProjectDocumentRow,
    *,
    excluded_session_row_ids: set[int] | None = None,
) -> None:
    if not document.result:
        document.source_set_stale = False
        return
    frozen_sources = [
        item
        for item in list(document.source_sessions or [])
        if isinstance(item, dict) and item.get("session_row_id") and item.get("brainstorm_row_id")
    ]
    document.source_set_stale = _project_has_new_grounded_sources(
        session,
        document=document,
        frozen_sources=frozen_sources,
        excluded_session_row_ids=excluded_session_row_ids,
    )
