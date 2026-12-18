"""The project brainstorm synthesis job: frozen sources, failure receipts and execution."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from sixsentences_server.core.db import (
    BrainstormProjectDocumentSourceRow,
    BrainstormProjectSynthesisRow,
    LiveCompanionAskRow,
    LiveCompanionSessionRow,
    Org,
    Project,
    db_session,
)
from sixsentences_server.core.entitlements import (
    consume_action_capacity,
    finish_ai_action,
    plan_for_org,
    question_settlement_cost,
)
from sixsentences_server.interviews.companion.hooks import ProjectBrainstormPoolFactory
from sixsentences_server.interviews.companion.limits import (
    LIVE_ASK_MODEL_ID,
    MAX_PROJECT_BRAINSTORM_INPUT_CHARS,
    MAX_PROJECT_BRAINSTORM_SEGMENTS,
    MAX_PROJECT_BRAINSTORM_SESSIONS,
)
from sixsentences_server.interviews.companion.payloads import _brainstorm_result
from sixsentences_server.interviews.companion.project_brainstorm import (
    _structure_project_brainstorm,
    _validated_project_brainstorm_result,
)
from sixsentences_server.interviews.companion.project_documents import (
    _project_has_new_grounded_sources,
)
from sixsentences_server.interviews.companion.records import (
    _begin_write,
    _canonical,
    _lock_project_document,
    _lock_project_synthesis,
    _sha256,
)
from sixsentences_server.interviews.companion.transcripts import _brainstorm_segments


def _fail_project_synthesis(
    session: Session,
    row: BrainstormProjectSynthesisRow,
    *,
    code: str,
    message: str,
    reservation_status: str,
) -> None:
    if row.status != "pending":
        return
    row.status = "failed"
    row.result = {}
    row.error_code = code
    row.error = message
    row.finished_at = datetime.now(UTC)
    finish_ai_action(session, row.action_id, status=reservation_status)


def _frozen_project_brainstorm_material(
    session: Session,
    row: BrainstormProjectSynthesisRow,
) -> tuple[list[dict[str, Any]], list[str], dict[tuple[str, str], str]]:
    """Rehydrate every immutable source without truncating or widening scope."""

    raw_sessions = list(dict(row.context_snapshot or {}).get("sessions") or [])
    if not 2 <= len(raw_sessions) <= MAX_PROJECT_BRAINSTORM_SESSIONS:
        raise ValueError("invalid frozen project brainstorm session count")
    material: list[dict[str, Any]] = []
    selected_ids: list[str] = []
    segment_text: dict[tuple[str, str], str] = {}
    total_segments = 0
    total_chars = 0
    for item in raw_sessions:
        if not isinstance(item, dict):
            raise ValueError("invalid frozen project brainstorm source")
        public_id = str(item.get("session_id") or "")
        session_row = session.scalar(
            select(LiveCompanionSessionRow).where(
                LiveCompanionSessionRow.id == int(item.get("session_row_id") or 0),
                LiveCompanionSessionRow.public_id == public_id,
                LiveCompanionSessionRow.org_id == row.org_id,
                LiveCompanionSessionRow.user_id == row.user_id,
                LiveCompanionSessionRow.project_id == row.project_id,
                LiveCompanionSessionRow.purpose == "brainstorm",
                LiveCompanionSessionRow.status == "completed",
            )
        )
        if session_row is None or public_id in selected_ids:
            raise ValueError("frozen project brainstorm session is unavailable")
        receipt = session.scalar(
            select(LiveCompanionAskRow).where(
                LiveCompanionAskRow.id == int(item.get("brainstorm_row_id") or 0),
                LiveCompanionAskRow.public_id == str(item.get("brainstorm_id") or ""),
                LiveCompanionAskRow.session_id == session_row.id,
                LiveCompanionAskRow.org_id == row.org_id,
                LiveCompanionAskRow.user_id == row.user_id,
                LiveCompanionAskRow.kind == "brainstorm",
                LiveCompanionAskRow.status == "completed",
                LiveCompanionAskRow.context_through_sequence
                == int(item.get("context_through_sequence") or 0),
            )
        )
        result = _brainstorm_result(receipt) if receipt is not None else None
        if (
            receipt is None
            or result is None
            or _sha256(_canonical(result)) != str(item.get("result_sha256") or "")
        ):
            raise ValueError("frozen individual brainstorm receipt is unavailable")
        segments = _brainstorm_segments(
            session,
            session_row.id,
            through_sequence=receipt.context_through_sequence,
        )
        total_segments += len(segments)
        total_chars += sum(len(segment.text) for segment in segments)
        if total_segments > MAX_PROJECT_BRAINSTORM_SEGMENTS:
            raise ValueError("project brainstorm exceeds its segment bound")
        if total_chars > MAX_PROJECT_BRAINSTORM_INPUT_CHARS:
            raise ValueError("project brainstorm exceeds its raw-text bound")
        for segment in segments:
            segment_text[(public_id, segment.client_event_id)] = segment.text
        material.append(
            {
                "session_id": public_id,
                "title": session_row.title,
                "brainstorm_id": receipt.public_id,
                "context_through_sequence": receipt.context_through_sequence,
                "structure": result,
            }
        )
        selected_ids.append(public_id)
    return material, selected_ids, segment_text


def terminalize_project_brainstorm_synthesis(
    session: Session,
    synthesis_id: int,
) -> None:
    """Expose a stable failure receipt after the queue exhausts its retries."""

    identity = session.execute(
        select(
            BrainstormProjectSynthesisRow.document_id,
            BrainstormProjectSynthesisRow.status,
        ).where(BrainstormProjectSynthesisRow.id == synthesis_id)
    ).one_or_none()
    if identity is None or identity.status != "pending":
        return
    _lock_project_document(session, int(identity.document_id))
    row = _lock_project_synthesis(session, synthesis_id)
    if row is not None:
        _fail_project_synthesis(
            session,
            row,
            code="project_brainstorm_unavailable",
            message="The project brainstorm could not be synthesized. Retry this selection.",
            reservation_status="failed",
        )


def execute_project_brainstorm_synthesis(
    synthesis_id: int,
    *,
    pool_factory: ProjectBrainstormPoolFactory,
) -> None:
    """Execute one revision-fenced project synthesis with a frozen source set."""

    with db_session() as session:
        _begin_write(session)
        identity = session.execute(
            select(
                BrainstormProjectSynthesisRow.project_id,
                BrainstormProjectSynthesisRow.document_id,
                BrainstormProjectSynthesisRow.status,
            ).where(BrainstormProjectSynthesisRow.id == synthesis_id)
        ).one_or_none()
        if identity is None or identity.status != "pending":
            return
        project_statement = select(Project).where(Project.id == int(identity.project_id))
        if session.get_bind().dialect.name != "sqlite":
            project_statement = project_statement.with_for_update()
        project = session.scalar(project_statement)
        document = _lock_project_document(session, int(identity.document_id))
        row = _lock_project_synthesis(session, synthesis_id)
        if row is None or row.status != "pending":
            return
        org = session.get(Org, row.org_id)
        if (
            project is None
            or document is None
            or org is None
            or project.org_id != row.org_id
            or document.org_id != row.org_id
            or document.user_id != row.user_id
            or document.project_id != row.project_id
        ):
            _fail_project_synthesis(
                session,
                row,
                code="project_brainstorm_scope_unavailable",
                message="The private project brainstorm scope is no longer available.",
                reservation_status="cancelled",
            )
            return
        if document.revision != row.base_revision:
            _fail_project_synthesis(
                session,
                row,
                code="project_brainstorm_revision_conflict",
                message="The project brainstorm document changed before synthesis started.",
                reservation_status="cancelled",
            )
            return
        try:
            material, selected_ids, segment_text = _frozen_project_brainstorm_material(session, row)
        except (TypeError, ValueError):
            _fail_project_synthesis(
                session,
                row,
                code="project_brainstorm_sources_unavailable",
                message="One or more frozen brainstorm sources are no longer available.",
                reservation_status="cancelled",
            )
            return
        row.started_at = row.started_at or datetime.now(UTC)
        snapshot = dict(row.context_snapshot or {})
        pool = pool_factory(session, org, row, row.action_id)
        project_name = project.name
        output_language: Literal["de", "en"] = "de" if row.output_language == "de" else "en"
        session.commit()
        result = _structure_project_brainstorm(
            pool,
            project_name=project_name,
            output_language=output_language,
            session_material=material,
            selected_session_ids=selected_ids,
            segment_text=segment_text,
        )

        session.commit()
        session.expire_all()
        _begin_write(session)
        identity = session.execute(
            select(
                BrainstormProjectSynthesisRow.project_id,
                BrainstormProjectSynthesisRow.document_id,
                BrainstormProjectSynthesisRow.status,
            ).where(BrainstormProjectSynthesisRow.id == synthesis_id)
        ).one_or_none()
        if identity is None or identity.status != "pending":
            return
        project_statement = select(Project).where(Project.id == int(identity.project_id))
        if session.get_bind().dialect.name != "sqlite":
            project_statement = project_statement.with_for_update()
        project = session.scalar(project_statement)
        document = _lock_project_document(session, int(identity.document_id))
        row = _lock_project_synthesis(session, synthesis_id)
        if row is None or row.status != "pending":
            return
        org = session.get(Org, row.org_id)
        if project is None or document is None or org is None:
            _fail_project_synthesis(
                session,
                row,
                code="project_brainstorm_scope_unavailable",
                message="The private project brainstorm scope is no longer available.",
                reservation_status="cancelled",
            )
            return
        if document.revision != row.base_revision:
            _fail_project_synthesis(
                session,
                row,
                code="project_brainstorm_revision_conflict",
                message="The project brainstorm document changed while synthesis was running.",
                reservation_status="cancelled",
            )
            return
        try:
            _, persisted_ids, persisted_segment_text = _frozen_project_brainstorm_material(
                session, row
            )
        except (TypeError, ValueError):
            _fail_project_synthesis(
                session,
                row,
                code="project_brainstorm_sources_unavailable",
                message="One or more frozen brainstorm sources are no longer available.",
                reservation_status="cancelled",
            )
            return
        validated = (
            _validated_project_brainstorm_result(
                result.model_dump(mode="json") if result is not None else None,
                selected_session_ids=persisted_ids,
                segment_text=persisted_segment_text,
            )
            if result is not None
            else None
        )
        if validated is None:
            _fail_project_synthesis(
                session,
                row,
                code="project_brainstorm_result_not_grounded",
                message="The project brainstorm could not be grounded in every frozen source.",
                reservation_status="settled",
            )
            return
        result_payload = validated.model_dump(mode="json")
        input_chars = int(snapshot.get("input_chars") or 0)
        work_units = max(1, int(snapshot.get("work_units") or 1))
        frozen_plan = str(snapshot.get("plan") or plan_for_org(org).tier)
        total_credits = row.base_credits + question_settlement_cost(
            work_units,
            plan=frozen_plan,
            input_chars=input_chars,
            requested_context_size=len(persisted_segment_text),
            sources_considered=len(persisted_segment_text),
            output_chars=len(_canonical(result_payload)),
        )
        if not row.settlement_charged:
            consume_action_capacity(
                session,
                org,
                action_id=row.action_id,
                credits=total_credits,
                action="question",
                model=LIVE_ASK_MODEL_ID,
            )
            row.settlement_charged = True
        row.status = "completed"
        row.result = result_payload
        row.error = ""
        row.error_code = ""
        row.finished_at = datetime.now(UTC)
        # AI output and human-authored content live in separate columns. This
        # update deliberately leaves manual_markdown/manual_revision untouched.
        frozen_sources = [
            item for item in list(snapshot.get("sessions") or []) if isinstance(item, dict)
        ]
        selected_session_row_ids = [int(item["session_row_id"]) for item in frozen_sources]
        session.execute(
            delete(BrainstormProjectDocumentSourceRow).where(
                BrainstormProjectDocumentSourceRow.document_id == document.id
            )
        )
        for source_session_id in selected_session_row_ids:
            session.add(
                BrainstormProjectDocumentSourceRow(
                    org_id=document.org_id,
                    user_id=document.user_id,
                    document_id=document.id,
                    session_id=source_session_id,
                )
            )
        document.result = result_payload
        document.source_sessions = frozen_sources
        document.source_set_stale = _project_has_new_grounded_sources(
            session,
            document=document,
            frozen_sources=frozen_sources,
        )
        document.revision += 1
        finish_ai_action(session, row.action_id)
        session.flush()
