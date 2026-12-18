"""JSON payloads of sessions, segments, asks, brainstorms and project documents."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sixsentences_server.config import get_settings
from sixsentences_server.core.db import (
    BrainstormProjectDocumentRow,
    BrainstormProjectSynthesisRow,
    InterviewRow,
    LiveCompanionAskRow,
    LiveCompanionSegmentRow,
    LiveCompanionSessionRow,
    Project,
)
from sixsentences_server.interviews.companion.models import (
    BrainstormResult,
    ProjectBrainstormResult,
)
from sixsentences_server.interviews.companion.records import _iso


def _project_json(project: Project | None) -> dict[str, Any] | None:
    return {"id": project.id, "name": project.name} if project is not None else None


def _session_payload(
    row: LiveCompanionSessionRow,
    *,
    project: Project | None,
    interview_public_id: str | None,
    segment_count: int,
    transcript_char_count: int,
    ask_count: int,
    last_segment_sequence: int,
) -> dict[str, Any]:
    """Serialize one session from already-scoped, explicitly supplied facts."""

    duration_ms = max(dict(row.last_segment_end_ms or {}).values(), default=0)
    settings = get_settings()
    return {
        "id": row.public_id,
        "title": row.title,
        "purpose": row.purpose,
        "project_id": row.project_id,
        "project": _project_json(project),
        "status": row.status,
        "language": row.language,
        "started_at": _iso(row.started_at),
        "ended_at": _iso(row.ended_at),
        "duration_ms": int(duration_ms),
        "consent": None if row.purpose == "brainstorm" else dict(row.consent or {}),
        "max_duration_ms": row.max_duration_ms,
        "segment_count": int(segment_count),
        "transcript_char_count": int(transcript_char_count),
        "ask_count": int(ask_count),
        "last_segment_sequence": int(last_segment_sequence),
        "completed_through_sequence": (
            int(last_segment_sequence) if row.status == "completed" else None
        ),
        "interview_id": interview_public_id,
        "web_url": (
            f"{settings.app_url.rstrip('/')}/brainstorming?session={row.public_id}"
            if row.purpose == "brainstorm"
            else f"{settings.app_url.rstrip('/')}/interviews?tab=live&session={row.public_id}"
        ),
        "revision": row.revision,
        "failure_reason": row.failure_reason,
        "created_at": _iso(row.created_at),
        "updated_at": _iso(row.updated_at),
    }


def _session_json(session: Session, row: LiveCompanionSessionRow) -> dict[str, Any]:
    project = session.get(Project, row.project_id) if row.project_id else None
    interview = session.get(InterviewRow, row.interview_id) if row.interview_id else None
    segment_count = (
        session.scalar(
            select(func.count(LiveCompanionSegmentRow.id)).where(
                LiveCompanionSegmentRow.session_id == row.id
            )
        )
        or 0
    )
    ask_count = (
        session.scalar(
            select(func.count(LiveCompanionAskRow.id)).where(
                LiveCompanionAskRow.session_id == row.id,
                LiveCompanionAskRow.kind == "ask",
            )
        )
        or 0
    )
    last_segment_sequence = session.scalar(
        select(func.max(LiveCompanionSegmentRow.sequence)).where(
            LiveCompanionSegmentRow.session_id == row.id
        )
    )
    transcript_char_count = (
        session.scalar(
            select(func.coalesce(func.sum(func.length(LiveCompanionSegmentRow.text)), 0)).where(
                LiveCompanionSegmentRow.session_id == row.id
            )
        )
        or 0
    )
    return _session_payload(
        row,
        project=project,
        interview_public_id=interview.public_id if interview is not None else None,
        segment_count=int(segment_count),
        transcript_char_count=int(transcript_char_count),
        ask_count=int(ask_count),
        last_segment_sequence=int(last_segment_sequence or 0),
    )


def _session_list_json(
    session: Session,
    rows: list[LiveCompanionSessionRow],
) -> list[dict[str, Any]]:
    """Serialize a bounded session page with a constant number of queries."""

    if not rows:
        return []
    session_ids = [row.id for row in rows]
    segment_stat_rows = session.execute(
        select(
            LiveCompanionSegmentRow.session_id,
            func.count(LiveCompanionSegmentRow.id),
            func.coalesce(func.sum(func.length(LiveCompanionSegmentRow.text)), 0),
            func.max(LiveCompanionSegmentRow.sequence),
        )
        .where(LiveCompanionSegmentRow.session_id.in_(session_ids))
        .group_by(LiveCompanionSegmentRow.session_id)
    ).all()
    segment_stats = {
        int(session_id): (
            int(segment_count),
            int(transcript_char_count or 0),
            int(last_segment_sequence or 0),
        )
        for session_id, segment_count, transcript_char_count, last_segment_sequence in (
            segment_stat_rows
        )
    }
    ask_counts = {
        int(session_id): int(ask_count)
        for session_id, ask_count in session.execute(
            select(
                LiveCompanionAskRow.session_id,
                func.count(LiveCompanionAskRow.id),
            )
            .where(
                LiveCompanionAskRow.session_id.in_(session_ids),
                LiveCompanionAskRow.kind == "ask",
            )
            .group_by(LiveCompanionAskRow.session_id)
        ).all()
    }
    org_id = rows[0].org_id
    project_ids = {row.project_id for row in rows if row.project_id is not None}
    projects = (
        {
            project.id: project
            for project in session.scalars(
                select(Project).where(
                    Project.id.in_(project_ids),
                    Project.org_id == org_id,
                )
            ).all()
        }
        if project_ids
        else {}
    )
    interview_ids = {row.interview_id for row in rows if row.interview_id is not None}
    interviews = (
        {
            interview.id: interview.public_id
            for interview in session.scalars(
                select(InterviewRow).where(
                    InterviewRow.id.in_(interview_ids),
                    InterviewRow.org_id == org_id,
                )
            ).all()
        }
        if interview_ids
        else {}
    )
    payloads: list[dict[str, Any]] = []
    for row in rows:
        segment_count, transcript_char_count, last_segment_sequence = segment_stats.get(
            row.id,
            (0, 0, 0),
        )
        payloads.append(
            _session_payload(
                row,
                project=(projects.get(row.project_id) if row.project_id is not None else None),
                interview_public_id=(
                    interviews.get(row.interview_id) if row.interview_id is not None else None
                ),
                segment_count=segment_count,
                transcript_char_count=transcript_char_count,
                ask_count=ask_counts.get(row.id, 0),
                last_segment_sequence=last_segment_sequence,
            )
        )
    return payloads


def _segment_json(row: LiveCompanionSegmentRow) -> dict[str, Any]:
    return {
        "id": row.client_event_id,
        "sequence": row.sequence,
        "channel": row.channel,
        "speaker": row.speaker,
        "start_ms": row.start_ms,
        "end_ms": row.end_ms,
        "text": row.text,
        "is_final": row.is_final,
        "created_at": _iso(row.created_at),
    }


def _ask_json(row: LiveCompanionAskRow) -> dict[str, Any]:
    receipt_code = "ask_pending" if row.status == "pending" else row.error_code or "ask_completed"
    return {
        "id": row.public_id,
        "client_request_id": row.client_request_id,
        "question": row.question,
        "status": row.status,
        "answer": row.answer,
        "error": row.error or None,
        "error_code": row.error_code or None,
        "code": receipt_code,
        "context_through_sequence": row.context_through_sequence,
        "transcript_sources": list(row.transcript_sources or []),
        "project_sources": list(row.project_sources or []),
        "created_at": _iso(row.created_at),
    }


def _brainstorm_result(row: LiveCompanionAskRow) -> dict[str, Any] | None:
    if row.status != "completed" or not row.result:
        return None
    try:
        return BrainstormResult.model_validate(row.result).model_dump(mode="json")
    except ValidationError:
        return None


def _brainstorm_json(row: LiveCompanionAskRow) -> dict[str, Any]:
    snapshot = dict(row.context_snapshot or {})
    result = _brainstorm_result(row)
    corrupted = row.status == "completed" and result is None
    return {
        "id": row.public_id,
        "client_request_id": row.client_request_id,
        "status": "failed" if corrupted else row.status,
        "output_language": str(snapshot.get("output_language") or "en"),
        "schema_version": int(snapshot.get("schema_version") or 1),
        "context_through_sequence": row.context_through_sequence,
        "result": result,
        "error": (
            "The structured brainstorm result is unavailable." if corrupted else row.error or None
        ),
        "error_code": ("brainstorm_result_unavailable" if corrupted else row.error_code or None),
        "created_at": _iso(row.created_at),
    }


def _project_brainstorm_result(
    value: dict[str, Any] | None,
) -> dict[str, Any] | None:
    if not value:
        return None
    try:
        return ProjectBrainstormResult.model_validate(value).model_dump(mode="json")
    except ValidationError:
        return None


def _project_source_sessions(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    return [
        {
            "session_id": str(item.get("session_id") or ""),
            "title": str(item.get("title") or ""),
            "brainstorm_id": str(item.get("brainstorm_id") or ""),
            "context_through_sequence": int(item.get("context_through_sequence") or 0),
        }
        for item in value
        if isinstance(item, dict) and item.get("session_id")
    ]


def _source_list_contains_session(value: Any, session_id: str) -> bool:
    return any(
        isinstance(item, dict) and str(item.get("session_id") or "") == session_id
        for item in (value if isinstance(value, list) else [])
    )


def _project_document_json(row: BrainstormProjectDocumentRow) -> dict[str, Any]:
    return {
        "id": row.public_id,
        "project_id": row.project_id,
        "revision": row.revision,
        "manual_markdown": row.manual_markdown,
        "manual_revision": row.manual_revision,
        "update_available": row.source_set_stale,
        "result": _project_brainstorm_result(dict(row.result or {})),
        "source_sessions": _project_source_sessions(row.source_sessions),
        "created_at": _iso(row.created_at),
        "updated_at": _iso(row.updated_at),
    }


def _project_synthesis_json(row: BrainstormProjectSynthesisRow) -> dict[str, Any]:
    snapshot = dict(row.context_snapshot or {})
    result = _project_brainstorm_result(dict(row.result or {}))
    corrupted = row.status == "completed" and result is None
    return {
        "id": row.public_id,
        "project_id": row.project_id,
        "document_id": snapshot.get("document_public_id"),
        "client_request_id": row.client_request_id,
        "retry_of_id": snapshot.get("retry_of_public_id"),
        "mode": row.mode,
        "output_language": row.output_language,
        "schema_version": int(snapshot.get("schema_version") or 1),
        "base_revision": row.base_revision,
        "status": "failed" if corrupted else row.status,
        "result": result,
        "source_sessions": _project_source_sessions(snapshot.get("sessions")),
        "error": (
            "The project brainstorm result is unavailable." if corrupted else row.error or None
        ),
        "error_code": (
            "project_brainstorm_result_unavailable" if corrupted else row.error_code or None
        ),
        "created_at": _iso(row.created_at),
        "started_at": _iso(row.started_at),
        "finished_at": _iso(row.finished_at),
    }


def _analysis_status(
    row: InterviewRow,
) -> Literal["queued", "completed", "failed", "unavailable"]:
    config = dict(row.config or {})
    if config.get("analyzing") is True:
        return "queued"
    if bool(row.analysis):
        return "completed"
    analyze_stage = next(
        (
            stage
            for stage in config.get("pipeline", [])
            if isinstance(stage, dict) and stage.get("id") == "analyze"
        ),
        None,
    )
    status = str((analyze_stage or {}).get("status") or "")
    if status == "completed":
        return "completed"
    if status in {"failed", "error"}:
        return "failed"
    return "unavailable"
