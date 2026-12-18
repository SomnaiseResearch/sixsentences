"""Text-only live companion and web brainstorm transcript materialization.

Clients own audio capture and speech recognition. This module accepts final
transcript text only; there is deliberately no audio or screen-upload field in
any request model. That keeps the desktop Companion and browser Brainstorming
surface on one private, durable synthesis pipeline without persisting raw audio.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, Literal

from fastapi import APIRouter, BackgroundTasks, Depends, FastAPI, HTTPException, Query, Response
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from sixsentences_server.config import get_settings
from sixsentences_server.core.auth import AuthContext
from sixsentences_server.core.db import (
    AuthToken,
    BrainstormProjectDocumentRow,
    BrainstormProjectDocumentSourceRow,
    BrainstormProjectSynthesisRow,
    BrainstormProjectSynthesisSourceRow,
    InterviewRow,
    InterviewSegmentRow,
    LiveCompanionAskRow,
    LiveCompanionEventRow,
    LiveCompanionSegmentRow,
    LiveCompanionSessionRow,
    Org,
    Project,
    User,
    db_session,
    fit_to_column,
)
from sixsentences_server.core.entitlements import (
    EntitlementError,
    begin_ai_action,
    check_can_ask,
    consume_action_capacity,
    finish_ai_action,
    plan_for_org,
    question_cost,
    question_settlement_cost,
)
from sixsentences_server.core.plans import Capability
from sixsentences_server.core.usage_policy import limit_answer
from sixsentences_server.interviews.analysis import InterviewAgentTurn, run_interview_agent
from sixsentences_server.interviews.companion.access import (
    _companion_plan,
    _device_name,
    _is_companion_key,
    _live_conflict,
    _owned_session,
    _project,
)
from sixsentences_server.interviews.companion.asks import (
    _fail_live_ask,
    _live_ask_action_id,
    _live_brainstorm_action_id,
)
from sixsentences_server.interviews.companion.brainstorm import _structure_brainstorm
from sixsentences_server.interviews.companion.evidence import _project_evidence
from sixsentences_server.interviews.companion.hooks import (
    LiveAskEnqueuer,
    LiveAskPoolFactory,
    ProjectBrainstormEnqueuer,
)
from sixsentences_server.interviews.companion.limits import (
    BRAINSTORM_MAX_CHUNKS,
    EVENT_PAGE_MAX,
    LIVE_ASK_HISTORY_TURNS,
    LIVE_ASK_MODEL_ID,
    LIVE_CONTEXT_CHARS,
    MAX_ACTIVE_SESSIONS_PER_USER,
    MAX_BATCH_SEGMENTS,
    MAX_BRAINSTORM_SEGMENTS,
    MAX_BRAINSTORM_TRANSCRIPT_CHARS,
    MAX_PROJECT_BRAINSTORM_INPUT_CHARS,
    MAX_PROJECT_BRAINSTORM_RETRIES,
    MAX_PROJECT_BRAINSTORM_SEGMENTS,
    MAX_PROJECT_BRAINSTORM_SESSIONS,
    MAX_SEGMENT_CHARS,
    MAX_SESSION_MS,
    MAX_SESSION_SEGMENTS,
    PROJECT_BRAINSTORM_PROMPT_CHARS,
)
from sixsentences_server.interviews.companion.models import (
    BrainstormDeleteChallenge,
    BrainstormResult,
    BrainstormSessionDeleteRequest,
    CompanionPairCreate,
    CompanionPairExchange,
    LiveAskCreate,
    LiveBrainstormCreate,
    LiveSegment,
    LiveSegmentBatch,
    LiveSessionCreate,
    LiveSessionPatch,
    ProjectBrainstormDocumentPatch,
    ProjectBrainstormSynthesisCreate,
    ProjectBrainstormSynthesisRetry,
)
from sixsentences_server.interviews.companion.payloads import (
    _analysis_status,
    _ask_json,
    _brainstorm_json,
    _brainstorm_result,
    _project_document_json,
    _project_synthesis_json,
    _segment_json,
    _session_json,
    _session_list_json,
)
from sixsentences_server.interviews.companion.project_documents import (
    _mark_project_brainstorm_source_available,
    _reconcile_project_document_freshness,
)
from sixsentences_server.interviews.companion.project_synthesis import (
    _fail_project_synthesis,
    _frozen_project_brainstorm_material,
)
from sixsentences_server.interviews.companion.records import (
    _begin_write,
    _canonical,
    _iso,
    _lock_live_ask,
    _lock_live_session,
    _lock_project_document,
    _lock_project_synthesis,
    _sha256,
)
from sixsentences_server.interviews.companion.sessions import _append_event, _reap_stale_sessions
from sixsentences_server.interviews.companion.transcripts import (
    _bounded_ask_history,
    _bounded_segments,
    _brainstorm_chunks,
    _brainstorm_segments,
)
from sixsentences_server.llm.pool import LLMPool


def _grounded_turn(
    pool: LLMPool,
    *,
    question: str,
    segments: list[LiveCompanionSegmentRow],
    title: str,
    language: str,
    project_evidence: list[dict[str, Any]],
    history: list[dict[str, str]],
) -> InterviewAgentTurn:
    transcript = [
        {
            "idx": index + 1,
            "speaker": row.speaker,
            "start_ms": row.start_ms,
            "end_ms": row.end_ms,
            "text": row.text,
        }
        for index, row in enumerate(segments)
    ]
    request = question + (
        "\n\nThe live transcript is a bounded evidence window. It may omit earlier "
        "or intervening turns; never treat absence from this window as proof that "
        "something was not said. Quote only the supplied numbered evidence."
    )
    for source in project_evidence:
        transcript.append(
            {
                "idx": len(transcript) + 1,
                "speaker": f"Project source: {source['title']}",
                "start_ms": 0,
                "end_ms": 0,
                "text": source["quote"],
            }
        )
    if project_evidence:
        request += (
            "\n\nSome numbered evidence items after the live transcript are verified project "
            "context. Use them only when relevant and cite their exact text like any other item."
        )
    return run_interview_agent(
        pool,
        request=request,
        segments=transcript,
        speakers={},
        title=title,
        analysis={},
        history=history,
        language=language,
        material_limit_chars=LIVE_CONTEXT_CHARS,
        max_tokens=900,
        max_answer_chars=3_600,
    )


def execute_live_companion_ask(
    ask_id: int,
    *,
    pool_factory: LiveAskPoolFactory,
) -> None:
    """Execute one frozen Live Ask snapshot with idempotent settlement."""

    with db_session() as session:
        _begin_write(session)
        initial_identity = session.execute(
            select(
                LiveCompanionAskRow.session_id,
                LiveCompanionAskRow.status,
                LiveCompanionAskRow.kind,
            ).where(LiveCompanionAskRow.id == ask_id)
        ).one_or_none()
        if initial_identity is None:
            return
        if initial_identity.status == "completed" and initial_identity.kind == "brainstorm":
            session.commit()
            _mark_project_brainstorm_source_available(ask_id)
            return
        if initial_identity.status != "pending":
            return
        live_session = _lock_live_session(session, int(initial_identity.session_id))
        answer = _lock_live_ask(session, ask_id)
        if answer is None or answer.status != "pending":
            return
        org = session.get(Org, answer.org_id)
        if (
            live_session is None
            or org is None
            or live_session.org_id != answer.org_id
            or live_session.user_id != answer.user_id
        ):
            _fail_live_ask(
                session,
                answer,
                code="session_unavailable",
                message="The live answer session is no longer available.",
                reservation_status="cancelled",
            )
            return
        try:
            segments = (
                _brainstorm_segments(
                    session,
                    answer.session_id,
                    through_sequence=answer.context_through_sequence,
                )
                if answer.kind == "brainstorm"
                else _bounded_segments(
                    session,
                    answer.session_id,
                    through_sequence=answer.context_through_sequence,
                    question=answer.question,
                )
            )
        except ValueError:
            _fail_live_ask(
                session,
                answer,
                code="brainstorm_too_large",
                message="This brainstorm exceeds the supported transcript size.",
                reservation_status="failed",
            )
            return
        if not segments:
            _fail_live_ask(
                session,
                answer,
                code="no_live_transcript",
                message="There is no transcript in this answer snapshot.",
                reservation_status="failed",
            )
            return
        snapshot = dict(answer.context_snapshot or {})
        project_evidence = [
            dict(item) for item in snapshot.get("project_evidence", []) if isinstance(item, dict)
        ]
        history = [
            {
                "role": str(item.get("role") or ""),
                "content": str(item.get("content") or ""),
            }
            for item in snapshot.get("history", [])
            if isinstance(item, dict)
            and item.get("role") in {"user", "assistant"}
            and str(item.get("content") or "")
        ]
        pool = pool_factory(session, org, answer, answer.action_id)
        # The reservation and queue row are already durable. Releasing the
        # short write lock here lets transcript ingestion continue during I/O.
        session.commit()
        brainstorm_result: BrainstormResult | None = None
        turn: InterviewAgentTurn | None = None
        if answer.kind == "brainstorm":
            brainstorm_result = _structure_brainstorm(
                pool,
                title=str(snapshot.get("title") or live_session.title),
                output_language=("de" if snapshot.get("output_language") == "de" else "en"),
                segments=segments,
            )
        else:
            turn = _grounded_turn(
                pool,
                question=answer.question,
                segments=segments,
                title=str(snapshot.get("title") or live_session.title),
                language=str(snapshot.get("language") or "en"),
                project_evidence=project_evidence,
                history=history,
            )

        # SQLite records provider usage through this session. Commit that
        # telemetry before acquiring the terminal write fence below.
        session.commit()
        session.expire_all()
        _begin_write(session)
        terminal_identity = session.execute(
            select(
                LiveCompanionAskRow.session_id,
                LiveCompanionAskRow.status,
            ).where(LiveCompanionAskRow.id == ask_id)
        ).one_or_none()
        if terminal_identity is None or terminal_identity.status != "pending":
            return
        live_session = _lock_live_session(session, int(terminal_identity.session_id))
        persisted = _lock_live_ask(session, ask_id)
        if persisted is None or persisted.status != "pending":
            return
        org = session.get(Org, persisted.org_id)
        if live_session is None or org is None:
            _fail_live_ask(
                session,
                persisted,
                code="session_unavailable",
                message="The live answer session is no longer available.",
                reservation_status="cancelled",
            )
            return
        # Re-read only immutable rows within the persisted cutoff so a retry
        # cannot observe transcript text appended after the 202 receipt.
        segments = (
            _brainstorm_segments(
                session,
                persisted.session_id,
                through_sequence=persisted.context_through_sequence,
            )
            if persisted.kind == "brainstorm"
            else _bounded_segments(
                session,
                persisted.session_id,
                through_sequence=persisted.context_through_sequence,
                question=persisted.question,
            )
        )
        snapshot = dict(persisted.context_snapshot or {})
        if persisted.kind == "brainstorm":
            if brainstorm_result is None:
                _fail_live_ask(
                    session,
                    persisted,
                    code="brainstorm_result_not_grounded",
                    message=(
                        "The brainstorm structure could not be grounded in the frozen transcript."
                    ),
                    reservation_status="settled",
                )
                return
            result_payload = brainstorm_result.model_dump(mode="json")
            input_chars = int(snapshot.get("input_chars") or 0)
            work_units = max(1, int(snapshot.get("work_units") or 1))
            frozen_plan = str(snapshot.get("plan") or plan_for_org(org).tier)
            total_credits = persisted.base_credits + question_settlement_cost(
                work_units,
                plan=frozen_plan,
                input_chars=input_chars,
                requested_context_size=len(segments),
                sources_considered=len(segments),
                output_chars=len(_canonical(result_payload)),
            )
            if not persisted.settlement_charged:
                consume_action_capacity(
                    session,
                    org,
                    action_id=persisted.action_id,
                    credits=total_credits,
                    action="question",
                    model=LIVE_ASK_MODEL_ID,
                )
                persisted.settlement_charged = True
            persisted.status = "completed"
            persisted.answer = ""
            persisted.result = result_payload
            persisted.error = ""
            persisted.error_code = ""
            persisted.transcript_sources = []
            persisted.project_sources = []
            live_session.revision += 1
            persisted.sequence = _append_event(
                session,
                live_session,
                "brainstorm",
                {
                    "kind": "brainstorm",
                    "id": persisted.public_id,
                    "client_request_id": persisted.client_request_id,
                    "status": "completed",
                    "context_through_sequence": persisted.context_through_sequence,
                },
            )
            finish_ai_action(session, persisted.action_id)
            session.flush()
            session.commit()
            _mark_project_brainstorm_source_available(persisted.id)
            return
        assert turn is not None
        project_evidence = [
            dict(item) for item in snapshot.get("project_evidence", []) if isinstance(item, dict)
        ]
        evidence_by_idx: dict[int, tuple[str, Any]] = {
            index + 1: ("transcript", segment) for index, segment in enumerate(segments)
        }
        evidence_by_idx.update(
            {
                len(segments) + index + 1: ("project", source)
                for index, source in enumerate(project_evidence)
            }
        )
        transcript_sources: list[dict[str, Any]] = []
        project_sources: list[dict[str, Any]] = []
        for quote in turn.quotes:
            if quote.get("verified") is not True:
                continue
            evidence = evidence_by_idx.get(int(quote.get("segment") or 0))
            if evidence is None:
                continue
            evidence_type, source = evidence
            verified_text = str(quote.get("text") or "")
            if evidence_type == "transcript":
                transcript_sources.append(
                    {
                        "segment_id": source.client_event_id,
                        "start_ms": source.start_ms,
                        "end_ms": source.end_ms,
                        "speaker": source.speaker,
                        "quote": verified_text,
                    }
                )
            else:
                receipt = dict(source)
                receipt["quote"] = verified_text
                project_sources.append(receipt)
        if not transcript_sources and not project_sources:
            _fail_live_ask(
                session,
                persisted,
                code="answer_not_grounded",
                message="The answer could not be grounded in the available evidence.",
                reservation_status="settled",
            )
            return

        input_chars = int(snapshot.get("input_chars") or len(persisted.question))
        frozen_plan = str(snapshot.get("plan") or plan_for_org(org).tier)
        total_credits = persisted.base_credits + question_settlement_cost(
            1,
            plan=frozen_plan,
            input_chars=input_chars,
            sources_considered=len(segments) + len(project_evidence),
            output_chars=len(turn.answer),
        )
        if not persisted.settlement_charged:
            consume_action_capacity(
                session,
                org,
                action_id=persisted.action_id,
                credits=total_credits,
                action="question",
                model=LIVE_ASK_MODEL_ID,
            )
            persisted.settlement_charged = True
        persisted.status = "completed"
        persisted.answer = turn.answer
        persisted.error = ""
        persisted.error_code = ""
        persisted.transcript_sources = transcript_sources
        persisted.project_sources = project_sources
        live_session.revision += 1
        persisted.sequence = _append_event(
            session,
            live_session,
            "ask",
            {
                "id": persisted.public_id,
                "client_request_id": persisted.client_request_id,
                "question": persisted.question,
                "answer": turn.answer,
                "transcript_sources": transcript_sources,
                "project_sources": project_sources,
                "context_through_sequence": persisted.context_through_sequence,
            },
        )
        finish_ai_action(session, persisted.action_id)
        session.flush()


def install_live_companion_routes(
    app: FastAPI,
    *,
    require_auth: Callable[..., AuthContext],
    enqueue_live_ask: LiveAskEnqueuer,
    cancel_live_asks: Callable[[Session, list[int]], None],
    enqueue_project_brainstorm: ProjectBrainstormEnqueuer,
    cancel_project_brainstorms: Callable[[Session, list[int]], None],
    enqueue_analysis: Callable[[BackgroundTasks, int, int], str],
    create_pair_code: Callable[[int, str, str | None], str],
    exchange_pair_code: Callable[[str, str], str | None],
) -> None:
    router = APIRouter(prefix="/interviews/live", tags=["live-companion"])

    def require_project_brainstorm_web_session(ctx: AuthContext) -> None:
        if ctx.token_kind != "session":
            raise HTTPException(
                403,
                "project brainstorm documents require an interactive web session",
            )

    def owned_project_document(
        session: Session,
        *,
        project_id: int,
        ctx: AuthContext,
        create: bool,
    ) -> BrainstormProjectDocumentRow | None:
        project_statement = select(Project).where(
            Project.id == project_id,
            Project.org_id == ctx.org_id,
        )
        if create and session.get_bind().dialect.name != "sqlite":
            project_statement = project_statement.with_for_update()
        if session.scalar(project_statement) is None:
            raise HTTPException(404, "project not found")
        statement = select(BrainstormProjectDocumentRow).where(
            BrainstormProjectDocumentRow.org_id == ctx.org_id,
            BrainstormProjectDocumentRow.user_id == ctx.user_id,
            BrainstormProjectDocumentRow.project_id == project_id,
        )
        if create and session.get_bind().dialect.name != "sqlite":
            statement = statement.with_for_update()
        document = session.scalar(statement)
        if document is None and create:
            document = BrainstormProjectDocumentRow(
                org_id=ctx.org_id,
                user_id=ctx.user_id,
                project_id=project_id,
                revision=0,
                manual_markdown="",
                manual_revision=0,
                source_set_stale=False,
                result={},
                source_sessions=[],
            )
            session.add(document)
            session.flush()
        return document

    def project_synthesis_source_snapshot(
        session: Session,
        *,
        project_id: int,
        session_ids: list[str] | None,
        ctx: AuthContext,
    ) -> tuple[list[dict[str, Any]], int, int]:
        filters = [
            LiveCompanionSessionRow.org_id == ctx.org_id,
            LiveCompanionSessionRow.user_id == ctx.user_id,
            LiveCompanionSessionRow.project_id == project_id,
            LiveCompanionSessionRow.purpose == "brainstorm",
            LiveCompanionSessionRow.status == "completed",
        ]
        if session_ids is not None:
            filters.append(LiveCompanionSessionRow.public_id.in_(session_ids))
        rows = list(
            session.scalars(
                select(LiveCompanionSessionRow)
                .where(*filters)
                .order_by(LiveCompanionSessionRow.id)
                .limit(MAX_PROJECT_BRAINSTORM_SESSIONS + 1)
            ).all()
        )
        if session_ids is not None:
            by_id = {row.public_id: row for row in rows}
            if len(by_id) != len(session_ids) or any(value not in by_id for value in session_ids):
                raise _live_conflict(
                    "project_brainstorm_session_scope_invalid",
                    "Every selected session must be your completed brainstorm in this project.",
                )
            rows = [by_id[value] for value in session_ids]
        if len(rows) < 2:
            raise _live_conflict(
                "project_brainstorm_requires_multiple_sessions",
                "Select at least two completed brainstorm sessions.",
            )
        if len(rows) > MAX_PROJECT_BRAINSTORM_SESSIONS:
            raise HTTPException(
                413,
                {
                    "code": "project_brainstorm_too_many_sessions",
                    "message": "A project synthesis supports at most 50 sessions.",
                },
            )
        snapshot: list[dict[str, Any]] = []
        total_segments = 0
        total_chars = 0
        prompt_material: list[dict[str, Any]] = []
        for source in rows:
            receipt = session.scalar(
                select(LiveCompanionAskRow)
                .where(
                    LiveCompanionAskRow.session_id == source.id,
                    LiveCompanionAskRow.org_id == ctx.org_id,
                    LiveCompanionAskRow.user_id == ctx.user_id,
                    LiveCompanionAskRow.kind == "brainstorm",
                    LiveCompanionAskRow.status == "completed",
                )
                .order_by(
                    LiveCompanionAskRow.context_through_sequence.desc(),
                    LiveCompanionAskRow.id.desc(),
                )
                .limit(1)
            )
            result = _brainstorm_result(receipt) if receipt is not None else None
            if receipt is None or result is None:
                raise _live_conflict(
                    "project_brainstorm_structure_required",
                    "Every selected session needs a completed grounded brainstorm structure.",
                )
            try:
                segments = _brainstorm_segments(
                    session,
                    source.id,
                    through_sequence=receipt.context_through_sequence,
                )
            except ValueError as exc:
                raise HTTPException(
                    413,
                    {
                        "code": "project_brainstorm_too_large",
                        "message": (
                            "The selected raw brainstorm sources exceed the supported bound."
                        ),
                    },
                ) from exc
            total_segments += len(segments)
            total_chars += sum(len(segment.text) for segment in segments)
            if (
                total_segments > MAX_PROJECT_BRAINSTORM_SEGMENTS
                or total_chars > MAX_PROJECT_BRAINSTORM_INPUT_CHARS
            ):
                raise HTTPException(
                    413,
                    {
                        "code": "project_brainstorm_too_large",
                        "message": (
                            "The selected raw brainstorm sources exceed the supported bound."
                        ),
                    },
                )
            snapshot.append(
                {
                    "session_id": source.public_id,
                    "session_row_id": source.id,
                    "title": source.title,
                    "brainstorm_id": receipt.public_id,
                    "brainstorm_row_id": receipt.id,
                    "context_through_sequence": receipt.context_through_sequence,
                    "result_sha256": _sha256(_canonical(result)),
                }
            )
            prompt_material.append(
                {
                    "session_id": source.public_id,
                    "title": source.title,
                    "brainstorm_id": receipt.public_id,
                    "context_through_sequence": receipt.context_through_sequence,
                    "structure": result,
                }
            )
        if len(_canonical(prompt_material)) > PROJECT_BRAINSTORM_PROMPT_CHARS - 4_000:
            raise HTTPException(
                413,
                {
                    "code": "project_brainstorm_too_large",
                    "message": (
                        "The selected structured brainstorm sources exceed the prompt bound."
                    ),
                },
            )
        return snapshot, total_segments, total_chars

    def create_project_synthesis_receipt(
        session: Session,
        *,
        project_id: int,
        body: ProjectBrainstormSynthesisCreate,
        ctx: AuthContext,
        background: BackgroundTasks,
    ) -> BrainstormProjectSynthesisRow:
        if body.include_all_completed == bool(body.session_ids):
            raise HTTPException(
                422,
                {
                    "code": "project_brainstorm_selection_invalid",
                    "message": (
                        "Provide unique session_ids or choose include_all_completed, not both."
                    ),
                },
            )
        if len(body.session_ids) != len(set(body.session_ids)):
            raise HTTPException(422, "session_ids must be unique")
        request_payload = {
            "project_id": project_id,
            **body.model_dump(mode="json"),
        }
        request_hash = _sha256(_canonical(request_payload))
        replay = session.scalar(
            select(BrainstormProjectSynthesisRow).where(
                BrainstormProjectSynthesisRow.org_id == ctx.org_id,
                BrainstormProjectSynthesisRow.user_id == ctx.user_id,
                BrainstormProjectSynthesisRow.client_request_id == body.client_request_id,
            )
        )
        if replay is not None:
            if replay.request_sha256 != request_hash or replay.project_id != project_id:
                raise _live_conflict(
                    "project_brainstorm_request_conflict",
                    "client_request_id is already bound to another synthesis request.",
                )
            return replay
        document = owned_project_document(
            session,
            project_id=project_id,
            ctx=ctx,
            create=True,
        )
        assert document is not None
        # Project/document locks serialize same-project creators on PostgreSQL.
        # Re-read the idempotency key after waiting so an identical concurrent
        # request replays its durable receipt instead of observing in-progress.
        replay = session.scalar(
            select(BrainstormProjectSynthesisRow).where(
                BrainstormProjectSynthesisRow.org_id == ctx.org_id,
                BrainstormProjectSynthesisRow.user_id == ctx.user_id,
                BrainstormProjectSynthesisRow.client_request_id == body.client_request_id,
            )
        )
        if replay is not None:
            if replay.request_sha256 != request_hash or replay.project_id != project_id:
                raise _live_conflict(
                    "project_brainstorm_request_conflict",
                    "client_request_id is already bound to another synthesis request.",
                )
            return replay
        if document.revision != body.expected_document_revision:
            raise HTTPException(
                409,
                {
                    "code": "project_brainstorm_revision_conflict",
                    "document": _project_document_json(document),
                },
            )
        active = session.scalar(
            select(BrainstormProjectSynthesisRow).where(
                BrainstormProjectSynthesisRow.document_id == document.id,
                BrainstormProjectSynthesisRow.status == "pending",
            )
        )
        if active is not None:
            raise HTTPException(
                409,
                {
                    "code": "project_brainstorm_in_progress",
                    "synthesis": _project_synthesis_json(active),
                },
            )
        selected_ids = None if body.include_all_completed else body.session_ids
        sources, total_segments, total_chars = project_synthesis_source_snapshot(
            session,
            project_id=project_id,
            session_ids=selected_ids,
            ctx=ctx,
        )
        work_units = max(1, (len(sources) + 9) // 10)
        org = session.get(Org, ctx.org_id)
        assert org is not None
        try:
            plan = check_can_ask(
                session,
                org,
                multiplier=work_units,
                input_chars=total_chars,
                context_size=total_segments,
            )
        except EntitlementError as exc:
            raise HTTPException(
                *limit_answer(
                    exc,
                    429,
                    {"code": exc.code, "message": "Project brainstorm cannot start right now."},
                )
            ) from exc
        base_credits = question_cost(
            work_units,
            plan=plan,
            input_chars=total_chars,
            context_size=total_segments,
        )
        action_id = (
            "project-brainstorm:"
            + _sha256(f"{ctx.user_id}:{project_id}:{body.client_request_id}:v1")[:42]
        )
        row = BrainstormProjectSynthesisRow(
            org_id=ctx.org_id,
            user_id=ctx.user_id,
            project_id=project_id,
            document_id=document.id,
            retry_of_id=None,
            client_request_id=body.client_request_id,
            request_sha256=request_hash,
            mode="all_completed" if body.include_all_completed else "selected",
            output_language=body.output_language,
            base_revision=document.revision,
            context_snapshot={
                "schema_version": body.schema_version,
                "document_public_id": document.public_id,
                "sessions": sources,
                "input_chars": total_chars,
                "segment_count": total_segments,
                "work_units": work_units,
                "plan": str(plan.tier),
                "retry_attempt": 0,
            },
            action_id=action_id,
            base_credits=base_credits,
            settlement_charged=False,
            status="pending",
            result={},
            error="",
            error_code="",
        )
        try:
            with session.begin_nested():
                session.add(row)
                session.flush()
        except IntegrityError as exc:
            replay = session.scalar(
                select(BrainstormProjectSynthesisRow).where(
                    BrainstormProjectSynthesisRow.org_id == ctx.org_id,
                    BrainstormProjectSynthesisRow.user_id == ctx.user_id,
                    BrainstormProjectSynthesisRow.client_request_id == body.client_request_id,
                )
            )
            if replay is not None:
                if replay.request_sha256 == request_hash and replay.project_id == project_id:
                    return replay
                raise _live_conflict(
                    "project_brainstorm_request_conflict",
                    "client_request_id is already bound to another synthesis request.",
                ) from exc
            active = session.scalar(
                select(BrainstormProjectSynthesisRow).where(
                    BrainstormProjectSynthesisRow.document_id == document.id,
                    BrainstormProjectSynthesisRow.status == "pending",
                )
            )
            if active is not None:
                raise HTTPException(
                    409,
                    {
                        "code": "project_brainstorm_in_progress",
                        "synthesis": _project_synthesis_json(active),
                    },
                ) from exc
            raise _live_conflict(
                "project_brainstorm_request_conflict",
                "This synthesis request conflicts with an existing receipt.",
            ) from exc
        for source in sources:
            session.add(
                BrainstormProjectSynthesisSourceRow(
                    org_id=ctx.org_id,
                    user_id=ctx.user_id,
                    synthesis_id=row.id,
                    session_id=int(source["session_row_id"]),
                    brainstorm_id=int(source["brainstorm_row_id"]),
                )
            )
        session.flush()
        try:
            begin_ai_action(
                session,
                org,
                action="live_companion_brainstorm",
                resource_type="brainstorm_project_document",
                resource_id=document.id,
                action_id=action_id,
                reserve_credits=base_credits,
            )
            enqueue_project_brainstorm(
                background,
                session,
                row.id,
                org.id,
            )
        except EntitlementError as exc:
            raise HTTPException(
                *limit_answer(
                    exc,
                    429,
                    {"code": exc.code, "message": "Project brainstorm cannot start right now."},
                )
            ) from exc
        return row

    def retry_project_synthesis_receipt(
        session: Session,
        *,
        project_id: int,
        prior: BrainstormProjectSynthesisRow,
        body: ProjectBrainstormSynthesisRetry,
        ctx: AuthContext,
        background: BackgroundTasks,
    ) -> BrainstormProjectSynthesisRow:
        request_payload = {
            "project_id": project_id,
            "retry_of_id": prior.public_id,
            **body.model_dump(mode="json"),
        }
        request_hash = _sha256(_canonical(request_payload))
        replay = session.scalar(
            select(BrainstormProjectSynthesisRow).where(
                BrainstormProjectSynthesisRow.org_id == ctx.org_id,
                BrainstormProjectSynthesisRow.user_id == ctx.user_id,
                BrainstormProjectSynthesisRow.client_request_id == body.client_request_id,
            )
        )
        if replay is not None:
            if replay.request_sha256 != request_hash or replay.retry_of_id != prior.id:
                raise _live_conflict(
                    "project_brainstorm_request_conflict",
                    "client_request_id is already bound to another synthesis request.",
                )
            return replay
        if prior.status != "failed":
            raise _live_conflict(
                "project_brainstorm_retry_unavailable",
                "Only a failed or cancelled synthesis can be retried.",
            )
        prior_snapshot = dict(prior.context_snapshot or {})
        retry_attempt = int(prior_snapshot.get("retry_attempt") or 0) + 1
        if retry_attempt > MAX_PROJECT_BRAINSTORM_RETRIES:
            raise _live_conflict(
                "project_brainstorm_retry_limit",
                "This frozen selection reached its retry limit.",
            )
        document = owned_project_document(
            session,
            project_id=project_id,
            ctx=ctx,
            create=True,
        )
        assert document is not None
        replay = session.scalar(
            select(BrainstormProjectSynthesisRow).where(
                BrainstormProjectSynthesisRow.org_id == ctx.org_id,
                BrainstormProjectSynthesisRow.user_id == ctx.user_id,
                BrainstormProjectSynthesisRow.client_request_id == body.client_request_id,
            )
        )
        if replay is not None:
            if replay.request_sha256 != request_hash or replay.retry_of_id != prior.id:
                raise _live_conflict(
                    "project_brainstorm_request_conflict",
                    "client_request_id is already bound to another synthesis request.",
                )
            return replay
        if document.revision != body.expected_document_revision:
            raise HTTPException(
                409,
                {
                    "code": "project_brainstorm_revision_conflict",
                    "document": _project_document_json(document),
                },
            )
        active = session.scalar(
            select(BrainstormProjectSynthesisRow).where(
                BrainstormProjectSynthesisRow.document_id == document.id,
                BrainstormProjectSynthesisRow.status == "pending",
            )
        )
        if active is not None:
            raise HTTPException(
                409,
                {
                    "code": "project_brainstorm_in_progress",
                    "synthesis": _project_synthesis_json(active),
                },
            )
        # Rehydrate now so retry acceptance never silently drops a deleted,
        # moved or changed frozen source.
        material, _selected_ids, segment_text = _frozen_project_brainstorm_material(session, prior)
        input_chars = sum(len(value) for value in segment_text.values())
        if len(_canonical(material)) > PROJECT_BRAINSTORM_PROMPT_CHARS - 4_000:
            raise HTTPException(
                413,
                {
                    "code": "project_brainstorm_too_large",
                    "message": "The frozen structured sources exceed the prompt bound.",
                },
            )
        work_units = max(1, (len(material) + 9) // 10)
        org = session.get(Org, ctx.org_id)
        assert org is not None
        try:
            plan = check_can_ask(
                session,
                org,
                multiplier=work_units,
                input_chars=input_chars,
                context_size=len(segment_text),
            )
        except EntitlementError as exc:
            raise HTTPException(
                *limit_answer(
                    exc,
                    429,
                    {"code": exc.code, "message": "Project brainstorm cannot start right now."},
                )
            ) from exc
        base_credits = question_cost(
            work_units,
            plan=plan,
            input_chars=input_chars,
            context_size=len(segment_text),
        )
        action_id = (
            "project-brainstorm:"
            + _sha256(f"{ctx.user_id}:{project_id}:{body.client_request_id}:v1")[:42]
        )
        snapshot = {
            **prior_snapshot,
            "document_public_id": document.public_id,
            "retry_of_public_id": prior.public_id,
            "input_chars": input_chars,
            "segment_count": len(segment_text),
            "work_units": work_units,
            "plan": str(plan.tier),
            "retry_attempt": retry_attempt,
        }
        row = BrainstormProjectSynthesisRow(
            org_id=ctx.org_id,
            user_id=ctx.user_id,
            project_id=project_id,
            document_id=document.id,
            retry_of_id=prior.id,
            client_request_id=body.client_request_id,
            request_sha256=request_hash,
            mode=prior.mode,
            output_language=prior.output_language,
            base_revision=document.revision,
            context_snapshot=snapshot,
            action_id=action_id,
            base_credits=base_credits,
            settlement_charged=False,
            status="pending",
            result={},
            error="",
            error_code="",
        )
        try:
            with session.begin_nested():
                session.add(row)
                session.flush()
        except IntegrityError as exc:
            replay = session.scalar(
                select(BrainstormProjectSynthesisRow).where(
                    BrainstormProjectSynthesisRow.org_id == ctx.org_id,
                    BrainstormProjectSynthesisRow.user_id == ctx.user_id,
                    BrainstormProjectSynthesisRow.client_request_id == body.client_request_id,
                )
            )
            if replay is not None:
                if replay.request_sha256 == request_hash and replay.retry_of_id == prior.id:
                    return replay
                raise _live_conflict(
                    "project_brainstorm_request_conflict",
                    "client_request_id is already bound to another synthesis request.",
                ) from exc
            active = session.scalar(
                select(BrainstormProjectSynthesisRow).where(
                    BrainstormProjectSynthesisRow.document_id == document.id,
                    BrainstormProjectSynthesisRow.status == "pending",
                )
            )
            if active is not None:
                raise HTTPException(
                    409,
                    {
                        "code": "project_brainstorm_in_progress",
                        "synthesis": _project_synthesis_json(active),
                    },
                ) from exc
            raise _live_conflict(
                "project_brainstorm_request_conflict",
                "This retry conflicts with an existing receipt.",
            ) from exc
        for source in list(snapshot.get("sessions") or []):
            if not isinstance(source, dict):
                raise _live_conflict(
                    "project_brainstorm_sources_unavailable",
                    "The frozen source association is unavailable.",
                )
            session.add(
                BrainstormProjectSynthesisSourceRow(
                    org_id=ctx.org_id,
                    user_id=ctx.user_id,
                    synthesis_id=row.id,
                    session_id=int(source["session_row_id"]),
                    brainstorm_id=int(source["brainstorm_row_id"]),
                )
            )
        session.flush()
        try:
            begin_ai_action(
                session,
                org,
                action="live_companion_brainstorm",
                resource_type="brainstorm_project_document",
                resource_id=document.id,
                action_id=action_id,
                reserve_credits=base_credits,
            )
            enqueue_project_brainstorm(background, session, row.id, org.id)
        except EntitlementError as exc:
            raise HTTPException(
                *limit_answer(
                    exc,
                    429,
                    {"code": exc.code, "message": "Project brainstorm cannot start right now."},
                )
            ) from exc
        return row

    @router.get("/brainstorm-projects/{project_id}/document")
    def get_project_brainstorm_document(
        project_id: int,
        ctx: AuthContext = Depends(require_auth),
    ) -> dict[str, Any]:
        require_project_brainstorm_web_session(ctx)
        with db_session() as session:
            _begin_write(session)
            _companion_plan(session, ctx, required=True)
            document = owned_project_document(
                session,
                project_id=project_id,
                ctx=ctx,
                create=True,
            )
            assert document is not None
            return _project_document_json(document)

    @router.patch("/brainstorm-projects/{project_id}/document")
    def patch_project_brainstorm_document(
        project_id: int,
        body: ProjectBrainstormDocumentPatch,
        ctx: AuthContext = Depends(require_auth),
    ) -> dict[str, Any]:
        require_project_brainstorm_web_session(ctx)
        with db_session() as session:
            _begin_write(session)
            _companion_plan(session, ctx, required=True)
            document = owned_project_document(
                session,
                project_id=project_id,
                ctx=ctx,
                create=True,
            )
            assert document is not None
            if document.revision != body.expected_revision:
                raise HTTPException(
                    409,
                    {
                        "code": "project_brainstorm_revision_conflict",
                        "document": _project_document_json(document),
                    },
                )
            active = session.scalar(
                select(BrainstormProjectSynthesisRow.id).where(
                    BrainstormProjectSynthesisRow.document_id == document.id,
                    BrainstormProjectSynthesisRow.status == "pending",
                )
            )
            if active is not None:
                raise _live_conflict(
                    "project_brainstorm_in_progress",
                    "Wait for or cancel the active project synthesis before editing.",
                )
            document.manual_markdown = body.manual_markdown
            document.manual_revision += 1
            document.revision += 1
            session.flush()
            return _project_document_json(document)

    @router.get("/brainstorm-projects/{project_id}/syntheses")
    def list_project_brainstorm_syntheses(
        project_id: int,
        limit: int = Query(default=20, ge=1, le=100),
        offset: int = Query(default=0, ge=0, le=10_000),
        ctx: AuthContext = Depends(require_auth),
    ) -> dict[str, Any]:
        require_project_brainstorm_web_session(ctx)
        with db_session() as session:
            _project(session, ctx, project_id)
            filters = [
                BrainstormProjectSynthesisRow.org_id == ctx.org_id,
                BrainstormProjectSynthesisRow.user_id == ctx.user_id,
                BrainstormProjectSynthesisRow.project_id == project_id,
            ]
            total = int(
                session.scalar(select(func.count(BrainstormProjectSynthesisRow.id)).where(*filters))
                or 0
            )
            rows = list(
                session.scalars(
                    select(BrainstormProjectSynthesisRow)
                    .where(*filters)
                    .order_by(BrainstormProjectSynthesisRow.id.desc())
                    .offset(offset)
                    .limit(limit)
                ).all()
            )
            return {
                "syntheses": [_project_synthesis_json(row) for row in rows],
                "total": total,
            }

    @router.get("/brainstorm-projects/{project_id}/syntheses/{synthesis_id}")
    def get_project_brainstorm_synthesis(
        project_id: int,
        synthesis_id: str,
        ctx: AuthContext = Depends(require_auth),
    ) -> dict[str, Any]:
        require_project_brainstorm_web_session(ctx)
        with db_session() as session:
            _project(session, ctx, project_id)
            row = session.scalar(
                select(BrainstormProjectSynthesisRow).where(
                    BrainstormProjectSynthesisRow.public_id == synthesis_id,
                    BrainstormProjectSynthesisRow.org_id == ctx.org_id,
                    BrainstormProjectSynthesisRow.user_id == ctx.user_id,
                    BrainstormProjectSynthesisRow.project_id == project_id,
                )
            )
            if row is None:
                raise HTTPException(404, "project brainstorm synthesis not found")
            return _project_synthesis_json(row)

    @router.post("/brainstorm-projects/{project_id}/syntheses")
    def create_project_brainstorm_synthesis(
        project_id: int,
        body: ProjectBrainstormSynthesisCreate,
        background: BackgroundTasks,
        response: Response,
        ctx: AuthContext = Depends(require_auth),
    ) -> dict[str, Any]:
        require_project_brainstorm_web_session(ctx)
        with db_session() as session:
            _begin_write(session)
            _companion_plan(session, ctx, required=True)
            row = create_project_synthesis_receipt(
                session,
                project_id=project_id,
                body=body,
                ctx=ctx,
                background=background,
            )
            if row.status == "pending":
                response.status_code = 202
            return _project_synthesis_json(row)

    @router.post("/brainstorm-projects/{project_id}/syntheses/{synthesis_id}/cancel")
    def cancel_project_brainstorm_synthesis(
        project_id: int,
        synthesis_id: str,
        ctx: AuthContext = Depends(require_auth),
    ) -> dict[str, Any]:
        require_project_brainstorm_web_session(ctx)
        with db_session() as session:
            _begin_write(session)
            document = owned_project_document(
                session,
                project_id=project_id,
                ctx=ctx,
                create=False,
            )
            if document is None:
                raise HTTPException(404, "project brainstorm synthesis not found")
            document = _lock_project_document(session, document.id)
            assert document is not None
            row = session.scalar(
                select(BrainstormProjectSynthesisRow).where(
                    BrainstormProjectSynthesisRow.public_id == synthesis_id,
                    BrainstormProjectSynthesisRow.document_id == document.id,
                    BrainstormProjectSynthesisRow.org_id == ctx.org_id,
                    BrainstormProjectSynthesisRow.user_id == ctx.user_id,
                )
            )
            if row is None:
                raise HTTPException(404, "project brainstorm synthesis not found")
            row = _lock_project_synthesis(session, row.id)
            assert row is not None
            if row.status == "pending":
                cancel_project_brainstorms(session, [row.id])
                _fail_project_synthesis(
                    session,
                    row,
                    code="project_brainstorm_cancelled",
                    message="The project brainstorm synthesis was cancelled.",
                    reservation_status="cancelled",
                )
            return _project_synthesis_json(row)

    @router.post("/brainstorm-projects/{project_id}/syntheses/{synthesis_id}/retry")
    def retry_project_brainstorm_synthesis(
        project_id: int,
        synthesis_id: str,
        body: ProjectBrainstormSynthesisRetry,
        background: BackgroundTasks,
        response: Response,
        ctx: AuthContext = Depends(require_auth),
    ) -> dict[str, Any]:
        require_project_brainstorm_web_session(ctx)
        with db_session() as session:
            _begin_write(session)
            _companion_plan(session, ctx, required=True)
            document = owned_project_document(
                session,
                project_id=project_id,
                ctx=ctx,
                create=False,
            )
            if document is None:
                raise HTTPException(404, "project brainstorm synthesis not found")
            prior = session.scalar(
                select(BrainstormProjectSynthesisRow).where(
                    BrainstormProjectSynthesisRow.public_id == synthesis_id,
                    BrainstormProjectSynthesisRow.document_id == document.id,
                    BrainstormProjectSynthesisRow.org_id == ctx.org_id,
                    BrainstormProjectSynthesisRow.user_id == ctx.user_id,
                )
            )
            if prior is None:
                raise HTTPException(404, "project brainstorm synthesis not found")
            try:
                row = retry_project_synthesis_receipt(
                    session,
                    project_id=project_id,
                    prior=prior,
                    body=body,
                    ctx=ctx,
                    background=background,
                )
            except (TypeError, ValueError) as exc:
                raise _live_conflict(
                    "project_brainstorm_sources_unavailable",
                    "One or more frozen brainstorm sources are no longer available.",
                ) from exc
            if row.status == "pending":
                response.status_code = 202
            return _project_synthesis_json(row)

    def create_brainstorm_receipt(
        session: Session,
        *,
        row: LiveCompanionSessionRow,
        body: LiveBrainstormCreate,
        ctx: AuthContext,
        background: BackgroundTasks,
    ) -> LiveCompanionAskRow:
        """Create or replay one synthesis for an immutable transcript version."""

        if row.purpose != "brainstorm":
            raise _live_conflict(
                "session_not_brainstorm",
                "Only a brainstorm session can be structured.",
            )
        if row.status not in {"recording", "completed"}:
            raise _live_conflict(
                "brainstorm_session_unavailable",
                "This brainstorm session can no longer be structured.",
            )
        latest_segment_sequence = session.scalar(
            select(func.max(LiveCompanionSegmentRow.sequence)).where(
                LiveCompanionSegmentRow.session_id == row.id
            )
        )
        if latest_segment_sequence is None:
            raise _live_conflict(
                "no_brainstorm_transcript",
                "There is no final brainstorm transcript to structure yet.",
            )
        if body.context_through_sequence > int(latest_segment_sequence):
            raise _live_conflict(
                "context_not_available",
                "The requested brainstorm snapshot has not arrived yet.",
            )
        exact_cutoff = session.scalar(
            select(LiveCompanionSegmentRow.id).where(
                LiveCompanionSegmentRow.session_id == row.id,
                LiveCompanionSegmentRow.sequence == body.context_through_sequence,
            )
        )
        if exact_cutoff is None:
            raise _live_conflict(
                "invalid_brainstorm_cutoff",
                "The brainstorm cutoff must identify an accepted transcript segment.",
            )
        payload = {
            "output_language": body.output_language,
            "context_through_sequence": body.context_through_sequence,
            "schema_version": body.schema_version,
        }
        request_payload_hash = _sha256(_canonical(payload))
        prior_client_request = session.scalar(
            select(LiveCompanionAskRow).where(
                LiveCompanionAskRow.session_id == row.id,
                LiveCompanionAskRow.client_request_id == body.client_request_id,
            )
        )
        if prior_client_request is not None:
            if (
                prior_client_request.kind != "brainstorm"
                or prior_client_request.request_sha256 != request_payload_hash
            ):
                raise _live_conflict(
                    "brainstorm_request_conflict",
                    "client_request_id is already bound to another live request.",
                )
            return prior_client_request
        # The session row is locked by every caller. Resolve an explicit POST
        # racing /complete to the same version row and economic action.
        prior_version = session.scalar(
            select(LiveCompanionAskRow).where(
                LiveCompanionAskRow.session_id == row.id,
                LiveCompanionAskRow.kind == "brainstorm",
                LiveCompanionAskRow.context_through_sequence == body.context_through_sequence,
                LiveCompanionAskRow.status == "pending",
            )
        )
        if prior_version is not None:
            raise HTTPException(
                409,
                {
                    "code": "brainstorm_in_progress",
                    "message": (
                        "This transcript version already has a pending brainstorm request."
                    ),
                    "brainstorm": _brainstorm_json(prior_version),
                },
            )
        try:
            segments = _brainstorm_segments(
                session,
                row.id,
                through_sequence=body.context_through_sequence,
            )
            chunks = _brainstorm_chunks(segments)
        except ValueError as exc:
            raise HTTPException(
                413,
                {
                    "code": "brainstorm_too_large",
                    "message": (
                        "This brainstorm is too large to structure with complete coverage."
                    ),
                },
            ) from exc
        if not segments:
            raise _live_conflict(
                "no_brainstorm_transcript",
                "There is no final brainstorm transcript in this snapshot.",
            )
        input_chars = len(row.title) + sum(len(item.text) for item in segments)
        work_units = len(chunks) + (1 if len(chunks) > 1 else 0)
        org = session.get(Org, ctx.org_id)
        assert org is not None
        try:
            plan = check_can_ask(
                session,
                org,
                multiplier=work_units,
                input_chars=input_chars,
                context_size=len(segments),
            )
        except EntitlementError as exc:
            raise HTTPException(
                *limit_answer(
                    exc, 429, {"code": exc.code, "message": "Brainstorm cannot start right now."}
                )
            ) from exc
        base_credits = question_cost(
            work_units,
            plan=plan,
            input_chars=input_chars,
            context_size=len(segments),
        )
        action_id = _live_brainstorm_action_id(
            row.public_id,
            body.client_request_id,
        )
        receipt = LiveCompanionAskRow(
            org_id=ctx.org_id,
            user_id=ctx.user_id,
            session_id=row.id,
            kind="brainstorm",
            client_request_id=body.client_request_id,
            question="Structure this brainstorm.",
            request_sha256=request_payload_hash,
            context_through_sequence=body.context_through_sequence,
            context_snapshot={
                "kind": "brainstorm",
                "schema_version": body.schema_version,
                "title": row.title,
                "output_language": body.output_language,
                "input_chars": input_chars,
                "segment_count": len(segments),
                "chunk_count": len(chunks),
                "work_units": work_units,
                "plan": str(plan.tier),
            },
            action_id=action_id,
            base_credits=base_credits,
            settlement_charged=False,
            status="pending",
            answer="",
            result={},
            error="",
            error_code="",
            transcript_sources=[],
            project_sources=[],
            sequence=0,
        )
        session.add(receipt)
        session.flush()
        try:
            begin_ai_action(
                session,
                org,
                action="live_companion_brainstorm",
                resource_type="live_companion_session",
                resource_id=row.id,
                action_id=action_id,
                reserve_credits=base_credits,
            )
            enqueue_live_ask(background, session, receipt.id, org.id, "brainstorm")
        except EntitlementError as exc:
            raise HTTPException(
                *limit_answer(
                    exc, 429, {"code": exc.code, "message": "Brainstorm cannot start right now."}
                )
            ) from exc
        return receipt

    @router.post("/pair")
    def pair(
        body: CompanionPairCreate,
        ctx: AuthContext = Depends(require_auth),
    ) -> dict[str, Any]:
        if ctx.token_kind != "session":
            raise HTTPException(403, "pairing requires an interactive session")
        with db_session() as session:
            _companion_plan(session, ctx, required=True)
        code = create_pair_code(
            ctx.user_id,
            body.code_challenge,
            _device_name(body.device_name),
        )
        return {
            "code": code,
            "state": body.state,
            "expires_in_seconds": 300,
            "deep_link": (f"sixsentences://companion/pair?code={code}&state={body.state}"),
        }

    @router.post("/pair/exchange")
    def pair_exchange(body: CompanionPairExchange) -> dict[str, Any]:
        api_key = exchange_pair_code(body.code, body.code_verifier)
        if api_key is None:
            raise HTTPException(401, "pairing code is invalid, expired or already used")
        return {
            "api_key": api_key,
            "scopes": ["companion:read", "companion:write"],
            "expires_in_days": 90,
        }

    @router.get("/devices")
    def devices(ctx: AuthContext = Depends(require_auth)) -> dict[str, Any]:
        if ctx.token_kind != "session":
            raise HTTPException(403, "connected devices require an interactive session")
        now = datetime.now(UTC)
        with db_session() as session:
            rows = session.scalars(
                select(AuthToken)
                .where(
                    AuthToken.org_id == ctx.org_id,
                    AuthToken.user_id == ctx.user_id,
                    AuthToken.kind == "api_key",
                    AuthToken.revoked_at.is_(None),
                    (AuthToken.expires_at.is_(None) | (AuthToken.expires_at > now)),
                )
                .order_by(AuthToken.id.desc())
            ).all()
            return {
                "devices": [
                    {
                        "id": row.id,
                        "name": row.name or "Live Companion",
                        "prefix": row.prefix,
                        "created_at": _iso(row.created_at),
                        "last_used_at": _iso(row.last_used_at),
                        "expires_at": _iso(row.expires_at),
                    }
                    for row in rows
                    if _is_companion_key(row)
                ]
            }

    @router.delete("/devices/{device_id}")
    def revoke_device(
        device_id: int,
        ctx: AuthContext = Depends(require_auth),
    ) -> dict[str, Any]:
        if ctx.token_kind != "session":
            raise HTTPException(403, "connected devices require an interactive session")
        with db_session() as session:
            _begin_write(session)
            row = session.scalar(
                select(AuthToken).where(
                    AuthToken.id == device_id,
                    AuthToken.org_id == ctx.org_id,
                    AuthToken.user_id == ctx.user_id,
                    AuthToken.kind == "api_key",
                    AuthToken.revoked_at.is_(None),
                )
            )
            if row is None or not _is_companion_key(row):
                raise HTTPException(404, "connected device not found")
            row.revoked_at = datetime.now(UTC)
            return {"id": row.id, "revoked": True}

    @router.get("/config")
    def config(ctx: AuthContext = Depends(require_auth)) -> dict[str, Any]:
        settings = get_settings()
        with db_session() as session:
            plan = _companion_plan(session, ctx, required=False)
            projects = session.scalars(
                select(Project)
                .where(Project.org_id == ctx.org_id, Project.status != "archived")
                .order_by(Project.name, Project.id)
                .limit(200)
            ).all()
        download_url = settings.live_companion_download_url.strip() or None
        enabled = plan.includes(Capability.RESEARCH_STUDIO)
        max_duration_ms = min(MAX_SESSION_MS, plan.max_interview_duration_ms)
        return {
            "account_id": f"user:{ctx.user_id}",
            "enabled": enabled,
            "required_capability": Capability.RESEARCH_STUDIO.value,
            "max_session_minutes": max_duration_ms // 60_000,
            "max_batch_segments": MAX_BATCH_SEGMENTS,
            "max_segment_chars": MAX_SEGMENT_CHARS,
            "session_purposes": ["conversation", "brainstorm"],
            "brainstorm": {
                "schema_version": 1,
                "output_languages": ["de", "en"],
                # Kept for existing Companion clients: their brainstorm
                # capture remains microphone-only. The additive web contract
                # also accepts final text explicitly entered by the creator.
                "microphone_only": True,
                "web_input_channels": ["typed", "microphone"],
                "raw_audio_upload": False,
                "max_transcript_chars": MAX_BRAINSTORM_TRANSCRIPT_CHARS,
                "max_segments": MAX_BRAINSTORM_SEGMENTS,
                "max_chunks": BRAINSTORM_MAX_CHUNKS,
            },
            "poll_interval_ms": 1_000,
            "projects": [{"id": row.id, "name": row.name} for row in projects],
            "desktop": {
                "status": "available" if download_url else "unavailable",
                "platforms": ["macos"],
                "download_url": download_url,
                "minimum_version": settings.live_companion_minimum_version.strip() or None,
                "permissions": ["microphone", "system_audio", "speech_recognition"],
            },
        }

    @router.get("/sessions")
    def list_sessions(
        limit: int = Query(default=100, ge=1, le=500),
        purpose: Literal["conversation", "brainstorm"] | None = Query(default=None),
        ctx: AuthContext = Depends(require_auth),
    ) -> dict[str, Any]:
        with db_session() as session:
            filters = [
                LiveCompanionSessionRow.org_id == ctx.org_id,
                LiveCompanionSessionRow.user_id == ctx.user_id,
            ]
            if purpose is not None:
                filters.append(LiveCompanionSessionRow.purpose == purpose)
            rows = session.scalars(
                select(LiveCompanionSessionRow)
                .where(*filters)
                .order_by(LiveCompanionSessionRow.id.desc())
                .limit(limit)
            ).all()
            return {
                "sessions": _session_list_json(session, list(rows)),
                "total": len(rows),
            }

    @router.post("/sessions", status_code=201)
    def create_session(
        body: LiveSessionCreate,
        ctx: AuthContext = Depends(require_auth),
    ) -> dict[str, Any]:
        if body.purpose == "conversation" and (
            body.consent is None or not body.consent.participants_notified
        ):
            raise HTTPException(
                422,
                {
                    "code": "conversation_consent_required",
                    "message": "Participants must be notified before capture starts.",
                },
            )
        if body.purpose == "brainstorm" and body.consent is not None:
            raise HTTPException(
                422,
                {
                    "code": "brainstorm_is_solo",
                    "message": "A solo brainstorm must not include participant consent.",
                },
            )
        consent = body.consent.model_dump() if body.consent is not None else {}
        with db_session() as session:
            _begin_write(session)
            plan = _companion_plan(session, ctx, required=True)
            # Serialize the active-slot decision in PostgreSQL. SQLite's
            # BEGIN IMMEDIATE above provides the equivalent writer fence.
            user_statement = select(User).where(
                User.id == ctx.user_id,
                User.org_id == ctx.org_id,
            )
            if session.get_bind().dialect.name != "sqlite":
                user_statement = user_statement.with_for_update()
            if session.scalar(user_statement) is None:
                raise HTTPException(401, "account no longer exists")
            now = datetime.now(UTC)
            _reap_stale_sessions(session, ctx, now=now)
            existing = session.scalar(
                select(LiveCompanionSessionRow).where(
                    LiveCompanionSessionRow.org_id == ctx.org_id,
                    LiveCompanionSessionRow.user_id == ctx.user_id,
                    LiveCompanionSessionRow.client_session_id == body.client_session_id,
                )
            )
            if existing is not None:
                expected = {
                    "title": body.title.strip(),
                    "purpose": body.purpose,
                    "project_id": body.project_id,
                    "language": body.language,
                    "consent": consent,
                }
                actual = {
                    "title": existing.title,
                    "purpose": existing.purpose,
                    "project_id": existing.project_id,
                    "language": existing.language,
                    "consent": dict(existing.consent or {}),
                }
                if actual != expected:
                    raise HTTPException(
                        409,
                        "client_session_id was already used for another session payload",
                    )
                return _session_json(session, existing)
            active = (
                session.scalar(
                    select(func.count(LiveCompanionSessionRow.id)).where(
                        LiveCompanionSessionRow.org_id == ctx.org_id,
                        LiveCompanionSessionRow.user_id == ctx.user_id,
                        LiveCompanionSessionRow.status == "recording",
                    )
                )
                or 0
            )
            if active >= MAX_ACTIVE_SESSIONS_PER_USER:
                raise HTTPException(409, "finish or cancel the active companion session first")
            _project(session, ctx, body.project_id)
            row = LiveCompanionSessionRow(
                org_id=ctx.org_id,
                user_id=ctx.user_id,
                project_id=body.project_id,
                client_session_id=body.client_session_id,
                title=body.title.strip(),
                purpose=body.purpose,
                language=body.language,
                consent=consent,
                max_duration_ms=min(MAX_SESSION_MS, plan.max_interview_duration_ms),
                started_at=now,
            )
            session.add(row)
            session.flush()
            _append_event(session, row, "session", {"status": "recording"})
            session.flush()
            return _session_json(session, row)

    @router.get("/sessions/{session_id}")
    def get_session(
        session_id: str,
        ctx: AuthContext = Depends(require_auth),
    ) -> dict[str, Any]:
        with db_session() as session:
            return _session_json(session, _owned_session(session, ctx, session_id))

    @router.patch("/sessions/{session_id}")
    def patch_session(
        session_id: str,
        body: LiveSessionPatch,
        ctx: AuthContext = Depends(require_auth),
    ) -> dict[str, Any]:
        with db_session() as session:
            _begin_write(session)
            probe = _owned_session(session, ctx, session_id)
            changed_fields = set(body.model_fields_set)
            completed_filing = probe.status == "completed" and probe.purpose == "brainstorm"
            if completed_filing and ctx.token_kind != "session":
                raise HTTPException(
                    403,
                    "Filing a completed brainstorm requires an interactive web session",
                )
            filing_fields = {
                "project_id",
                "invalidate_project_document",
                "expected_revision",
                "invalidation_challenge",
            }
            if body.invalidate_project_document and not completed_filing:
                raise HTTPException(
                    422,
                    "document invalidation applies only when moving a completed brainstorm",
                )
            if body.expected_revision is not None and not completed_filing:
                raise HTTPException(
                    422,
                    "expected_revision applies only to completed brainstorm filing",
                )
            if body.invalidate_project_document and body.invalidation_challenge is None:
                raise HTTPException(
                    422,
                    "invalidation_challenge is required when invalidating a project document",
                )
            if body.invalidation_challenge is not None and not body.invalidate_project_document:
                raise HTTPException(422, "invalidation_challenge requires explicit invalidation")
            if body.invalidate_project_document and body.project_id == probe.project_id:
                raise HTTPException(422, "choose a different project before invalidating")
            if probe.status != "recording" and not (
                completed_filing
                and "project_id" in changed_fields
                and changed_fields <= filing_fields
            ):
                raise HTTPException(
                    409,
                    "only project filing can change on a completed brainstorm session",
                )
            if completed_filing:
                old_project_id = probe.project_id
                relevant_project_ids = sorted(
                    {value for value in (old_project_id, body.project_id) if value is not None}
                )
                project_statement = (
                    select(Project)
                    .where(
                        Project.org_id == ctx.org_id,
                        Project.id.in_(relevant_project_ids),
                    )
                    .order_by(Project.id)
                )
                if session.get_bind().dialect.name != "sqlite":
                    project_statement = project_statement.with_for_update()
                locked_projects = {item.id for item in session.scalars(project_statement).all()}
                if body.project_id is not None and body.project_id not in locked_projects:
                    raise HTTPException(404, "project not found")
                document_statement = (
                    select(BrainstormProjectDocumentRow)
                    .where(
                        BrainstormProjectDocumentRow.org_id == ctx.org_id,
                        BrainstormProjectDocumentRow.user_id == ctx.user_id,
                        BrainstormProjectDocumentRow.project_id.in_(relevant_project_ids),
                    )
                    .order_by(BrainstormProjectDocumentRow.project_id)
                )
                if session.get_bind().dialect.name != "sqlite":
                    document_statement = document_statement.with_for_update()
                documents = {
                    item.project_id: item for item in session.scalars(document_statement).all()
                }
                row = _owned_session(session, ctx, session_id, for_update=True)
                if (
                    row.status != "completed"
                    or row.purpose != "brainstorm"
                    or row.project_id != old_project_id
                ):
                    raise _live_conflict(
                        "brainstorm_session_changed",
                        "The brainstorm session changed while its project filing was locked.",
                    )
                if body.expected_revision is not None and row.revision != body.expected_revision:
                    raise HTTPException(
                        409,
                        {
                            "code": "brainstorm_session_revision_conflict",
                            "session": _session_json(session, row),
                        },
                    )
                if body.project_id != old_project_id:
                    pending = session.scalar(
                        select(BrainstormProjectSynthesisRow.id).where(
                            BrainstormProjectSynthesisRow.org_id == ctx.org_id,
                            BrainstormProjectSynthesisRow.user_id == ctx.user_id,
                            BrainstormProjectSynthesisRow.project_id.in_(relevant_project_ids),
                            BrainstormProjectSynthesisRow.status == "pending",
                        )
                    )
                    if pending is not None:
                        raise _live_conflict(
                            "project_brainstorm_in_progress",
                            (
                                "Wait for or cancel the active project synthesis "
                                "before filing this session."
                            ),
                        )
                    old_document = (
                        documents.get(old_project_id) if old_project_id is not None else None
                    )
                    old_document_has_source = (
                        old_document is not None
                        and session.scalar(
                            select(BrainstormProjectDocumentSourceRow.id).where(
                                BrainstormProjectDocumentSourceRow.document_id == old_document.id,
                                BrainstormProjectDocumentSourceRow.session_id == row.id,
                            )
                        )
                        is not None
                    )
                    if old_document_has_source:
                        if not body.invalidate_project_document:
                            assert old_document is not None
                            raise HTTPException(
                                409,
                                {
                                    "code": "brainstorm_session_already_synthesized",
                                    "message": (
                                        "This session is part of its current project document. "
                                        "Confirm invalidation to move it without stale evidence."
                                    ),
                                    "challenge": {
                                        "session_revision": row.revision,
                                        "source_project_id": old_project_id,
                                        "source_document_id": old_document.public_id,
                                        "source_document_revision": old_document.revision,
                                    },
                                },
                            )
                        assert old_document is not None
                        challenge = body.invalidation_challenge
                        assert challenge is not None
                        if (
                            challenge.session_revision != row.revision
                            or challenge.source_project_id != old_project_id
                            or challenge.source_document_id != old_document.public_id
                            or challenge.source_document_revision != old_document.revision
                        ):
                            raise _live_conflict(
                                "brainstorm_filing_challenge_stale",
                                (
                                    "The session or source document changed; "
                                    "request a new confirmation."
                                ),
                            )
                        old_document.result = {}
                        old_document.source_sessions = []
                        old_document.source_set_stale = False
                        old_document.revision += 1
                        session.execute(
                            delete(BrainstormProjectDocumentSourceRow).where(
                                BrainstormProjectDocumentSourceRow.document_id == old_document.id
                            )
                        )
                    elif body.invalidate_project_document:
                        raise _live_conflict(
                            "brainstorm_filing_challenge_stale",
                            "The session is no longer a source of the project document.",
                        )
                    target_document = (
                        documents.get(body.project_id) if body.project_id is not None else None
                    )
                    row.project_id = body.project_id
                    if (
                        old_document is not None
                        and old_document.result
                        and not old_document_has_source
                    ):
                        _reconcile_project_document_freshness(
                            session,
                            old_document,
                            excluded_session_row_ids={row.id},
                        )
                    if target_document is not None and target_document.result:
                        _reconcile_project_document_freshness(
                            session,
                            target_document,
                        )
                row.revision += 1
                _append_event(
                    session,
                    row,
                    "session",
                    {"status": row.status, "updated": True},
                )
                session.flush()
                return _session_json(session, row)

            row = _owned_session(session, ctx, session_id, for_update=True)
            if body.title is not None:
                row.title = body.title.strip()
            if body.language is not None:
                row.language = body.language
            if "project_id" in body.model_fields_set:
                _project(session, ctx, body.project_id)
                row.project_id = body.project_id
            row.revision += 1
            _append_event(session, row, "session", {"status": row.status, "updated": True})
            session.flush()
            return _session_json(session, row)

    @router.post("/sessions/{session_id}/segments")
    def append_segments(
        session_id: str,
        body: LiveSegmentBatch,
        ctx: AuthContext = Depends(require_auth),
    ) -> dict[str, Any]:
        if len({item.client_event_id for item in body.segments}) != len(body.segments):
            raise HTTPException(422, "client_event_id must be unique within one batch")
        for item in body.segments:
            if item.end_ms <= item.start_ms:
                raise HTTPException(422, "segment end_ms must be greater than start_ms")
            if not item.text.strip():
                raise HTTPException(422, "segment text must not be blank")
        with db_session() as session:
            _begin_write(session)
            row = _owned_session(session, ctx, session_id, for_update=True)
            if row.status != "recording":
                raise HTTPException(409, "this companion session is not recording")
            if row.purpose == "brainstorm" and any(
                item.channel not in {"microphone", "typed"} for item in body.segments
            ):
                raise _live_conflict(
                    "brainstorm_microphone_only",
                    "Solo brainstorm sessions accept microphone or typed transcript only.",
                )
            if row.purpose != "brainstorm" and any(
                item.channel == "typed" for item in body.segments
            ):
                raise _live_conflict(
                    "typed_input_requires_brainstorm",
                    "Typed transcript input is available only in brainstorm sessions.",
                )
            count = (
                session.scalar(
                    select(func.count(LiveCompanionSegmentRow.id)).where(
                        LiveCompanionSegmentRow.session_id == row.id
                    )
                )
                or 0
            )
            ids = [item.client_event_id for item in body.segments]
            existing = {
                item.client_event_id: item
                for item in session.scalars(
                    select(LiveCompanionSegmentRow).where(
                        LiveCompanionSegmentRow.session_id == row.id,
                        LiveCompanionSegmentRow.client_event_id.in_(ids),
                    )
                ).all()
            }
            channel_ends = {
                key: int(value) for key, value in dict(row.last_segment_end_ms or {}).items()
            }
            accepted: list[tuple[LiveSegment, str]] = []
            duplicates = 0
            for item in body.segments:
                payload = item.model_dump(mode="json")
                digest = _sha256(_canonical(payload))
                prior = existing.get(item.client_event_id)
                if prior is not None:
                    if prior.payload_sha256 != digest:
                        raise HTTPException(
                            409,
                            "client_event_id was already used for different text",
                        )
                    duplicates += 1
                    continue
                previous_end = channel_ends.get(item.channel, 0)
                if item.start_ms < previous_end:
                    raise HTTPException(409, f"{item.channel} timecodes must be monotonic")
                channel_ends[item.channel] = item.end_ms
                accepted.append((item, digest))
            segment_limit = (
                MAX_BRAINSTORM_SEGMENTS if row.purpose == "brainstorm" else MAX_SESSION_SEGMENTS
            )
            if count + len(accepted) > segment_limit:
                if row.purpose == "brainstorm":
                    raise HTTPException(
                        413,
                        {
                            "code": "brainstorm_too_many_segments",
                            "message": (
                                "This brainstorm reached its complete-coverage segment limit."
                            ),
                        },
                    )
                raise HTTPException(413, "this session reached its transcript segment limit")
            if row.purpose == "brainstorm":
                current_chars = (
                    session.scalar(
                        select(
                            func.coalesce(
                                func.sum(func.length(LiveCompanionSegmentRow.text)),
                                0,
                            )
                        ).where(LiveCompanionSegmentRow.session_id == row.id)
                    )
                    or 0
                )
                added_chars = sum(len(item.text.strip()) for item, _digest in accepted)
                if int(current_chars) + added_chars > MAX_BRAINSTORM_TRANSCRIPT_CHARS:
                    raise HTTPException(
                        413,
                        {
                            "code": "brainstorm_too_large",
                            "message": (
                                "This brainstorm reached its complete-coverage transcript limit."
                            ),
                        },
                    )
            if any(item.end_ms > row.max_duration_ms for item, _digest in accepted):
                raise HTTPException(413, "this session reached its duration limit")
            for item, digest in accepted:
                row.revision += 1
                sequence = _append_event(
                    session,
                    row,
                    "segment",
                    {
                        "segment_id": item.client_event_id,
                        "channel": item.channel,
                        "speaker": item.speaker.strip(),
                        "start_ms": item.start_ms,
                        "end_ms": item.end_ms,
                        "text": item.text.strip(),
                        "is_final": True,
                    },
                )
                session.add(
                    LiveCompanionSegmentRow(
                        org_id=ctx.org_id,
                        user_id=ctx.user_id,
                        session_id=row.id,
                        client_event_id=item.client_event_id,
                        payload_sha256=digest,
                        sequence=sequence,
                        channel=item.channel,
                        speaker=item.speaker.strip(),
                        start_ms=item.start_ms,
                        end_ms=item.end_ms,
                        text=item.text.strip(),
                        is_final=True,
                    )
                )
            row.last_segment_end_ms = channel_ends
            session.flush()
            last_segment_sequence = session.scalar(
                select(func.max(LiveCompanionSegmentRow.sequence)).where(
                    LiveCompanionSegmentRow.session_id == row.id
                )
            )
            assert last_segment_sequence is not None
            return {
                "accepted": len(accepted),
                "duplicates": duplicates,
                "revision": row.revision,
                "transcript_char_count": int(
                    session.scalar(
                        select(
                            func.coalesce(
                                func.sum(func.length(LiveCompanionSegmentRow.text)),
                                0,
                            )
                        ).where(LiveCompanionSegmentRow.session_id == row.id)
                    )
                    or 0
                ),
                # This is the stable cutoff accepted by POST /ask. Session
                # and answer events use the separate /events cursor.
                "last_event_sequence": int(last_segment_sequence),
            }

    @router.get("/sessions/{session_id}/segments/{client_event_id}")
    def exact_segment(
        session_id: str,
        client_event_id: str,
        ctx: AuthContext = Depends(require_auth),
    ) -> dict[str, Any]:
        """Resolve one old evidence anchor without widening creator scope."""

        if (
            not 8 <= len(client_event_id) <= 100
            or re.fullmatch(r"[A-Za-z0-9_.:-]+", client_event_id) is None
        ):
            raise HTTPException(404, "live companion segment not found")
        with db_session() as session:
            row = _owned_session(session, ctx, session_id)
            if row.purpose != "brainstorm":
                raise HTTPException(404, "live companion segment not found")
            segment = session.scalar(
                select(LiveCompanionSegmentRow).where(
                    LiveCompanionSegmentRow.session_id == row.id,
                    LiveCompanionSegmentRow.org_id == ctx.org_id,
                    LiveCompanionSegmentRow.user_id == ctx.user_id,
                    LiveCompanionSegmentRow.client_event_id == client_event_id,
                )
            )
            if segment is None:
                raise HTTPException(404, "live companion segment not found")
            return _segment_json(segment)

    @router.get("/sessions/{session_id}/events")
    def events(
        session_id: str,
        after: int = Query(default=0, ge=0),
        limit: int = Query(default=200, ge=1, le=EVENT_PAGE_MAX),
        ctx: AuthContext = Depends(require_auth),
    ) -> dict[str, Any]:
        with db_session() as session:
            row = _owned_session(session, ctx, session_id)
            events = session.scalars(
                select(LiveCompanionEventRow)
                .where(
                    LiveCompanionEventRow.session_id == row.id,
                    LiveCompanionEventRow.sequence > after,
                )
                .order_by(LiveCompanionEventRow.sequence)
                .limit(limit + 1)
            ).all()
            page = events[:limit]
            cursor = page[-1].sequence if page else after
            return {
                "events": [
                    {
                        "sequence": item.sequence,
                        "type": item.event_type,
                        "created_at": _iso(item.created_at),
                        "payload": dict(item.payload or {}),
                    }
                    for item in page
                ],
                "cursor": cursor,
                "has_more": len(events) > limit,
                "session": _session_json(session, row),
            }

    @router.get("/sessions/{session_id}/asks")
    def asks(
        session_id: str,
        ctx: AuthContext = Depends(require_auth),
    ) -> list[dict[str, Any]]:
        with db_session() as session:
            row = _owned_session(session, ctx, session_id)
            items = session.scalars(
                select(LiveCompanionAskRow)
                .where(
                    LiveCompanionAskRow.session_id == row.id,
                    LiveCompanionAskRow.kind == "ask",
                )
                .order_by(LiveCompanionAskRow.id)
            ).all()
            return [_ask_json(item) for item in items]

    @router.post("/sessions/{session_id}/ask")
    def ask(
        session_id: str,
        body: LiveAskCreate,
        background: BackgroundTasks,
        response: Response,
        ctx: AuthContext = Depends(require_auth),
    ) -> dict[str, Any]:
        question = body.question.strip()
        request_payload_hash = _sha256(
            _canonical(
                {
                    "question": question,
                    "context_through_sequence": body.context_through_sequence,
                }
            )
        )
        with db_session() as session:
            _begin_write(session)
            _companion_plan(session, ctx, required=True)
            row = _owned_session(session, ctx, session_id, for_update=True)
            if row.purpose != "conversation":
                raise _live_conflict(
                    "session_not_conversation",
                    "Live questions are available only in conversation sessions.",
                )
            previous = session.scalar(
                select(LiveCompanionAskRow).where(
                    LiveCompanionAskRow.session_id == row.id,
                    LiveCompanionAskRow.client_request_id == body.client_request_id,
                )
            )
            if previous is not None:
                if previous.kind != "ask" or previous.request_sha256 != request_payload_hash:
                    raise _live_conflict(
                        "ask_request_conflict",
                        "client_request_id was already used for another request snapshot.",
                    )
                if previous.status == "pending":
                    response.status_code = 202
                return _ask_json(previous)
            if row.status != "recording":
                raise _live_conflict(
                    "session_not_recording",
                    "Live questions require a recording session.",
                )
            latest_segment_sequence = session.scalar(
                select(func.max(LiveCompanionSegmentRow.sequence)).where(
                    LiveCompanionSegmentRow.session_id == row.id
                )
            )
            if latest_segment_sequence is None:
                raise _live_conflict(
                    "no_live_transcript",
                    "There is no final live transcript to answer from yet.",
                )
            context_through_sequence = (
                body.context_through_sequence
                if body.context_through_sequence is not None
                else int(latest_segment_sequence)
            )
            if context_through_sequence > int(latest_segment_sequence):
                raise _live_conflict(
                    "context_not_available",
                    "The requested transcript snapshot has not arrived yet.",
                )
            segments = _bounded_segments(
                session,
                row.id,
                through_sequence=context_through_sequence,
                question=question,
            )
            if not segments:
                raise _live_conflict(
                    "no_live_transcript",
                    "There is no final live transcript in this snapshot.",
                )
            org = session.get(Org, ctx.org_id)
            assert org is not None
            action_id = _live_ask_action_id(row.public_id, body.client_request_id)
            available_project_sources = _project_evidence(session, row)
            previous_asks = list(
                session.scalars(
                    select(LiveCompanionAskRow)
                    .where(
                        LiveCompanionAskRow.session_id == row.id,
                        LiveCompanionAskRow.kind == "ask",
                        LiveCompanionAskRow.status == "completed",
                    )
                    .order_by(LiveCompanionAskRow.id.desc())
                    .limit(LIVE_ASK_HISTORY_TURNS)
                ).all()
            )
            ask_history = _bounded_ask_history(previous_asks, request=question)
            ask_input_chars = len(question) + sum(
                len(message["content"]) for message in ask_history
            )
            try:
                plan = check_can_ask(
                    session,
                    org,
                    multiplier=1,
                    input_chars=ask_input_chars,
                )
            except EntitlementError as exc:
                raise HTTPException(
                    *limit_answer(
                        exc,
                        429,
                        {"code": exc.code, "message": "Live answer cannot start right now."},
                    )
                ) from exc
            base_credits = question_cost(
                1,
                plan=plan,
                input_chars=ask_input_chars,
            )
            answer = LiveCompanionAskRow(
                org_id=ctx.org_id,
                user_id=ctx.user_id,
                session_id=row.id,
                kind="ask",
                client_request_id=body.client_request_id,
                question=question,
                request_sha256=request_payload_hash,
                context_through_sequence=context_through_sequence,
                context_snapshot={
                    "title": row.title,
                    "language": ctx.language,
                    "history": ask_history,
                    "project_evidence": available_project_sources,
                    "input_chars": ask_input_chars,
                    "plan": str(plan.tier),
                },
                action_id=action_id,
                base_credits=base_credits,
                settlement_charged=False,
                status="pending",
                answer="",
                result={},
                error="",
                error_code="",
                transcript_sources=[],
                project_sources=[],
                sequence=0,
            )
            session.add(answer)
            session.flush()
            try:
                begin_ai_action(
                    session,
                    org,
                    action="live_companion_ask",
                    resource_type="live_companion_session",
                    resource_id=row.id,
                    action_id=action_id,
                    reserve_credits=base_credits,
                )
                enqueue_live_ask(background, session, answer.id, org.id, "ask")
            except EntitlementError as exc:
                raise HTTPException(
                    *limit_answer(
                        exc,
                        429,
                        {"code": exc.code, "message": "Live answer cannot start right now."},
                    )
                ) from exc
            response.status_code = 202
            return _ask_json(answer)

    @router.get("/sessions/{session_id}/brainstorms")
    def brainstorms(
        session_id: str,
        limit: int = Query(default=100, ge=1, le=500),
        ctx: AuthContext = Depends(require_auth),
    ) -> dict[str, Any]:
        with db_session() as session:
            row = _owned_session(session, ctx, session_id)
            if row.purpose != "brainstorm":
                raise _live_conflict(
                    "session_not_brainstorm",
                    "Only a brainstorm session has structured brainstorm results.",
                )
            items = session.scalars(
                select(LiveCompanionAskRow)
                .where(
                    LiveCompanionAskRow.session_id == row.id,
                    LiveCompanionAskRow.kind == "brainstorm",
                )
                .order_by(LiveCompanionAskRow.id.desc())
                .limit(limit)
            ).all()
            return {"brainstorms": [_brainstorm_json(item) for item in items]}

    @router.get("/sessions/{session_id}/brainstorms/{brainstorm_id}")
    def get_brainstorm(
        session_id: str,
        brainstorm_id: str,
        ctx: AuthContext = Depends(require_auth),
    ) -> dict[str, Any]:
        with db_session() as session:
            row = _owned_session(session, ctx, session_id)
            if row.purpose != "brainstorm":
                raise _live_conflict(
                    "session_not_brainstorm",
                    "Only a brainstorm session has structured brainstorm results.",
                )
            receipt = session.scalar(
                select(LiveCompanionAskRow).where(
                    LiveCompanionAskRow.public_id == brainstorm_id,
                    LiveCompanionAskRow.session_id == row.id,
                    LiveCompanionAskRow.kind == "brainstorm",
                )
            )
            if receipt is None:
                raise HTTPException(404, "brainstorm result not found")
            return _brainstorm_json(receipt)

    @router.post("/sessions/{session_id}/brainstorms")
    def create_brainstorm(
        session_id: str,
        body: LiveBrainstormCreate,
        background: BackgroundTasks,
        response: Response,
        ctx: AuthContext = Depends(require_auth),
    ) -> dict[str, Any]:
        with db_session() as session:
            _begin_write(session)
            _companion_plan(session, ctx, required=True)
            row = _owned_session(session, ctx, session_id, for_update=True)
            receipt = create_brainstorm_receipt(
                session,
                row=row,
                body=body,
                ctx=ctx,
                background=background,
            )
            if receipt.status == "pending":
                response.status_code = 202
            return _brainstorm_json(receipt)

    @router.post("/sessions/{session_id}/brainstorms/{brainstorm_id}/cancel")
    def cancel_brainstorm(
        session_id: str,
        brainstorm_id: str,
        ctx: AuthContext = Depends(require_auth),
    ) -> dict[str, Any]:
        with db_session() as session:
            _begin_write(session)
            row = _owned_session(session, ctx, session_id, for_update=True)
            if row.purpose != "brainstorm":
                raise _live_conflict(
                    "session_not_brainstorm",
                    "Only a brainstorm session has structured brainstorm results.",
                )
            receipt = session.scalar(
                select(LiveCompanionAskRow).where(
                    LiveCompanionAskRow.public_id == brainstorm_id,
                    LiveCompanionAskRow.session_id == row.id,
                    LiveCompanionAskRow.kind == "brainstorm",
                )
            )
            if receipt is None:
                raise HTTPException(404, "brainstorm result not found")
            if receipt.status == "pending":
                cancel_live_asks(session, [receipt.id])
                _fail_live_ask(
                    session,
                    receipt,
                    code="brainstorm_cancelled",
                    message="The brainstorm structure was cancelled.",
                    reservation_status="cancelled",
                )
            return _brainstorm_json(receipt)

    @router.post("/sessions/{session_id}/cancel")
    def cancel(
        session_id: str,
        ctx: AuthContext = Depends(require_auth),
    ) -> dict[str, Any]:
        with db_session() as session:
            _begin_write(session)
            row = _owned_session(session, ctx, session_id, for_update=True)
            if row.status == "completed":
                raise HTTPException(409, "a completed session cannot be cancelled")
            if row.purpose == "brainstorm":
                pending = list(
                    session.scalars(
                        select(LiveCompanionAskRow).where(
                            LiveCompanionAskRow.session_id == row.id,
                            LiveCompanionAskRow.kind == "brainstorm",
                            LiveCompanionAskRow.status == "pending",
                        )
                    ).all()
                )
                cancel_live_asks(session, [item.id for item in pending])
                for item in pending:
                    _fail_live_ask(
                        session,
                        item,
                        code="brainstorm_cancelled",
                        message="The brainstorm structure was cancelled with its session.",
                        reservation_status="cancelled",
                    )
            if row.status != "cancelled":
                row.status = "cancelled"
                row.ended_at = datetime.now(UTC)
                row.revision += 1
                _append_event(session, row, "session", {"status": "cancelled"})
            session.flush()
            return _session_json(session, row)

    @router.post("/sessions/{session_id}/complete")
    def complete(
        session_id: str,
        background: BackgroundTasks,
        response: Response,
        body: LiveBrainstormCreate | None = None,
        ctx: AuthContext = Depends(require_auth),
    ) -> dict[str, Any]:
        with db_session() as session:
            _begin_write(session)
            row = _owned_session(session, ctx, session_id, for_update=True)
            if row.purpose == "brainstorm":
                if body is None:
                    raise HTTPException(
                        422,
                        {
                            "code": "brainstorm_complete_payload_required",
                            "message": (
                                "Completing a brainstorm requires its idempotent synthesis payload."
                            ),
                        },
                    )
                if row.status not in {"recording", "completed"}:
                    raise HTTPException(
                        409,
                        "only a recording or completed brainstorm can be structured",
                    )
                latest_segment_sequence = session.scalar(
                    select(func.max(LiveCompanionSegmentRow.sequence)).where(
                        LiveCompanionSegmentRow.session_id == row.id
                    )
                )
                if latest_segment_sequence is None:
                    raise HTTPException(409, "cannot complete an empty brainstorm")
                if body.context_through_sequence != int(latest_segment_sequence):
                    raise _live_conflict(
                        "brainstorm_cutoff_mismatch",
                        "Complete must confirm the latest accepted transcript segment.",
                    )
                receipt = create_brainstorm_receipt(
                    session,
                    row=row,
                    body=body,
                    ctx=ctx,
                    background=background,
                )
                if row.status == "recording":
                    row.status = "completed"
                    row.ended_at = datetime.now(UTC)
                    row.revision += 1
                    _append_event(
                        session,
                        row,
                        "session",
                        {
                            "status": "completed",
                            "purpose": "brainstorm",
                            "completed_through_sequence": int(latest_segment_sequence),
                            "brainstorm_id": receipt.public_id,
                        },
                    )
                session.flush()
                if receipt.status == "pending":
                    response.status_code = 202
                payload = {
                    "session": _session_json(session, row),
                    "brainstorm": _brainstorm_json(receipt),
                }
                if receipt.status == "completed":
                    receipt_id = receipt.id
                    session.commit()
                    _mark_project_brainstorm_source_available(receipt_id)
                return payload
            if body is not None:
                raise HTTPException(
                    422,
                    {
                        "code": "conversation_complete_has_no_payload",
                        "message": "Conversation completion does not accept a body.",
                    },
                )
            if row.status == "completed" and row.interview_id is not None:
                interview = session.get(InterviewRow, row.interview_id)
                assert interview is not None
                return {
                    "session": _session_json(session, row),
                    "interview_id": interview.public_id,
                    "analysis_status": _analysis_status(interview),
                }
            if row.status != "recording":
                raise HTTPException(409, "only a recording session can be completed")
            segments = session.scalars(
                select(LiveCompanionSegmentRow)
                .where(LiveCompanionSegmentRow.session_id == row.id)
                .order_by(LiveCompanionSegmentRow.start_ms, LiveCompanionSegmentRow.sequence)
            ).all()
            if not segments:
                raise HTTPException(409, "cannot complete an empty live transcript")
            speakers: dict[str, str] = {}
            speaker_labels: dict[str, str] = {}
            for segment in segments:
                if segment.speaker not in speaker_labels:
                    label = f"S{len(speaker_labels) + 1}"
                    speaker_labels[segment.speaker] = label
                    speakers[label] = segment.speaker
            interview = InterviewRow(
                org_id=row.org_id,
                project_id=row.project_id,
                title=fit_to_column(InterviewRow.title, row.title),
                kind="live",
                language=row.language,
                status="ready",
                duration_ms=max(segment.end_ms for segment in segments),
                byte_size=0,
                audio_removed=True,
                speakers=speakers,
                analysis={},
                config={
                    "pipeline": [],
                    "active_stage": "",
                    "analyzing": False,
                    "segment_count": len(segments),
                    "revision": 1,
                    "source": "desktop_live_companion",
                    "live_session_id": row.public_id,
                    "ui_language": ctx.language,
                    "consent": dict(row.consent or {}),
                    "audio_stored": False,
                },
            )
            session.add(interview)
            session.flush()
            for index, segment in enumerate(segments, start=1):
                session.add(
                    InterviewSegmentRow(
                        org_id=row.org_id,
                        interview_id=interview.id,
                        idx=index,
                        speaker=speaker_labels[segment.speaker],
                        start_ms=segment.start_ms,
                        end_ms=segment.end_ms,
                        text=segment.text,
                    )
                )
            row.interview_id = interview.id
            row.status = "completed"
            row.ended_at = datetime.now(UTC)
            row.revision += 1
            _append_event(
                session,
                row,
                "session",
                {"status": "completed", "interview_id": interview.public_id},
            )
            session.flush()
            public_id = interview.public_id
            numeric_id = interview.id
            payload = _session_json(session, row)
        analysis_status = enqueue_analysis(background, numeric_id, ctx.org_id)
        return {
            "session": payload,
            "interview_id": public_id,
            "analysis_status": analysis_status,
        }

    @router.delete("/sessions/{session_id}")
    def delete_session(
        session_id: str,
        body: BrainstormSessionDeleteRequest | None = None,
        ctx: AuthContext = Depends(require_auth),
    ) -> dict[str, bool]:
        if ctx.token_kind == "api_key":
            raise HTTPException(403, "deleting a companion session requires an interactive session")
        with db_session() as session:
            _begin_write(session)
            probe = _owned_session(session, ctx, session_id)
            referenced_project_ids = set(
                session.scalars(
                    select(BrainstormProjectDocumentRow.project_id)
                    .join(
                        BrainstormProjectDocumentSourceRow,
                        BrainstormProjectDocumentSourceRow.document_id
                        == BrainstormProjectDocumentRow.id,
                    )
                    .where(
                        BrainstormProjectDocumentSourceRow.org_id == ctx.org_id,
                        BrainstormProjectDocumentSourceRow.user_id == ctx.user_id,
                        BrainstormProjectDocumentSourceRow.session_id == probe.id,
                    )
                ).all()
            )
            referenced_project_ids.update(
                session.scalars(
                    select(BrainstormProjectSynthesisRow.project_id)
                    .join(
                        BrainstormProjectSynthesisSourceRow,
                        BrainstormProjectSynthesisSourceRow.synthesis_id
                        == BrainstormProjectSynthesisRow.id,
                    )
                    .where(
                        BrainstormProjectSynthesisSourceRow.org_id == ctx.org_id,
                        BrainstormProjectSynthesisSourceRow.user_id == ctx.user_id,
                        BrainstormProjectSynthesisSourceRow.session_id == probe.id,
                    )
                ).all()
            )
            if probe.project_id is not None:
                referenced_project_ids.add(probe.project_id)
            project_statement = (
                select(Project)
                .where(
                    Project.org_id == ctx.org_id,
                    Project.id.in_(sorted(referenced_project_ids)),
                )
                .order_by(Project.id)
            )
            if session.get_bind().dialect.name != "sqlite":
                project_statement = project_statement.with_for_update()
            locked_project_ids = {
                project.id for project in session.scalars(project_statement).all()
            }
            document_statement = (
                select(BrainstormProjectDocumentRow)
                .where(
                    BrainstormProjectDocumentRow.org_id == ctx.org_id,
                    BrainstormProjectDocumentRow.user_id == ctx.user_id,
                    BrainstormProjectDocumentRow.project_id.in_(locked_project_ids),
                )
                .order_by(BrainstormProjectDocumentRow.project_id)
            )
            if session.get_bind().dialect.name != "sqlite":
                document_statement = document_statement.with_for_update()
            locked_documents = list(session.scalars(document_statement).all())
            affected_document_ids = set(
                session.scalars(
                    select(BrainstormProjectDocumentSourceRow.document_id).where(
                        BrainstormProjectDocumentSourceRow.org_id == ctx.org_id,
                        BrainstormProjectDocumentSourceRow.user_id == ctx.user_id,
                        BrainstormProjectDocumentSourceRow.session_id == probe.id,
                    )
                ).all()
            )
            affected_documents = [
                document for document in locked_documents if document.id in affected_document_ids
            ]
            synthesis_statement = (
                select(BrainstormProjectSynthesisRow)
                .join(
                    BrainstormProjectSynthesisSourceRow,
                    BrainstormProjectSynthesisSourceRow.synthesis_id
                    == BrainstormProjectSynthesisRow.id,
                )
                .where(
                    BrainstormProjectSynthesisSourceRow.org_id == ctx.org_id,
                    BrainstormProjectSynthesisSourceRow.user_id == ctx.user_id,
                    BrainstormProjectSynthesisSourceRow.session_id == probe.id,
                )
                .order_by(
                    BrainstormProjectSynthesisRow.project_id,
                    BrainstormProjectSynthesisRow.id,
                )
            )
            if session.get_bind().dialect.name != "sqlite":
                synthesis_statement = synthesis_statement.with_for_update()
            affected_syntheses = list(session.scalars(synthesis_statement).unique().all())
            row = _owned_session(session, ctx, session_id, for_update=True)
            if row.project_id is not None and row.project_id not in locked_project_ids:
                raise _live_conflict(
                    "brainstorm_delete_challenge_stale",
                    "The session filing changed; request deletion again.",
                )
            if row.status == "recording":
                raise HTTPException(409, "cancel the active session before deleting it")
            if row.purpose == "brainstorm" and (affected_documents or affected_syntheses):
                pending_count = sum(item.status == "pending" for item in affected_syntheses)
                impact_payload = {
                    "session_revision": row.revision,
                    "documents": [
                        {"id": item.public_id, "revision": item.revision}
                        for item in affected_documents
                    ],
                    "syntheses": [
                        {
                            "id": item.public_id,
                            "status": item.status,
                            "request_sha256": item.request_sha256,
                        }
                        for item in affected_syntheses
                    ],
                }
                challenge = BrainstormDeleteChallenge(
                    session_revision=row.revision,
                    impact_sha256=_sha256(_canonical(impact_payload)),
                    affected_document_count=len(affected_documents),
                    affected_synthesis_count=len(affected_syntheses),
                    pending_synthesis_count=pending_count,
                )
                if body is None:
                    raise HTTPException(
                        409,
                        {
                            "code": "brainstorm_session_delete_requires_cleanup",
                            "message": (
                                "Deleting this session also removes its project "
                                "synthesis history and current AI document layer. "
                                "Manual project notes are preserved."
                            ),
                            "challenge": challenge.model_dump(mode="json"),
                        },
                    )
                if body.cleanup_challenge != challenge:
                    raise HTTPException(
                        409,
                        {
                            "code": "brainstorm_delete_challenge_stale",
                            "message": (
                                "The session or affected project synthesis changed; "
                                "request deletion again."
                            ),
                            "challenge": challenge.model_dump(mode="json"),
                        },
                    )
                pending_syntheses = [
                    item for item in affected_syntheses if item.status == "pending"
                ]
                cancel_project_brainstorms(
                    session,
                    [item.id for item in pending_syntheses],
                )
                for synthesis in pending_syntheses:
                    finish_ai_action(session, synthesis.action_id, status="cancelled")
                document_ids = [item.id for item in affected_documents]
                synthesis_ids = [item.id for item in affected_syntheses]
                if document_ids:
                    session.execute(
                        delete(BrainstormProjectDocumentSourceRow).where(
                            BrainstormProjectDocumentSourceRow.document_id.in_(document_ids)
                        )
                    )
                    for document in affected_documents:
                        document.result = {}
                        document.source_sessions = []
                        document.source_set_stale = False
                        document.revision += 1
                if synthesis_ids:
                    session.execute(
                        delete(BrainstormProjectSynthesisSourceRow).where(
                            BrainstormProjectSynthesisSourceRow.synthesis_id.in_(synthesis_ids)
                        )
                    )
                    session.execute(
                        delete(BrainstormProjectSynthesisRow).where(
                            BrainstormProjectSynthesisRow.id.in_(synthesis_ids)
                        )
                    )
            pending_asks = list(
                session.scalars(
                    select(LiveCompanionAskRow).where(
                        LiveCompanionAskRow.session_id == row.id,
                        LiveCompanionAskRow.status == "pending",
                    )
                ).all()
            )
            cancel_live_asks(session, [item.id for item in pending_asks])
            for pending in pending_asks:
                _fail_live_ask(
                    session,
                    pending,
                    code="session_deleted",
                    message="The live answer was cancelled because its session was deleted.",
                    reservation_status="cancelled",
                )
            session.execute(
                delete(LiveCompanionEventRow).where(LiveCompanionEventRow.session_id == row.id)
            )
            session.execute(
                delete(LiveCompanionAskRow).where(LiveCompanionAskRow.session_id == row.id)
            )
            session.execute(
                delete(LiveCompanionSegmentRow).where(LiveCompanionSegmentRow.session_id == row.id)
            )
            current_document = next(
                (
                    document
                    for document in locked_documents
                    if document.project_id == row.project_id
                ),
                None,
            )
            if (
                row.purpose == "brainstorm"
                and current_document is not None
                and current_document not in affected_documents
            ):
                _reconcile_project_document_freshness(
                    session,
                    current_document,
                    excluded_session_row_ids={row.id},
                )
            session.delete(row)
            return {"deleted": True}

    # These routes participate in the API-key allowlist audit, which inspects
    # concrete app routes. FastAPI 0.116+ stores include_router() as one lazy
    # wrapper, so attach this self-contained router's already-built APIRoutes.
    app.router.routes.extend(router.routes)
