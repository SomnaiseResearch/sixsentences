"""Which paper, selection or workspace action a chat turn refers to."""

import re
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sixsentences_server.agent.actions import workspace_actions_requested
from sixsentences_server.chat.intents import _WORKSPACE_CONTINUATION_CANCEL
from sixsentences_server.chat.sources.works import _work_from_shared_url, _work_record
from sixsentences_server.chat.work_ids import _URL_IN_MESSAGE, _WORK_ID_IN, _normalize_work_id
from sixsentences_server.core.db import ChatMessageRow, DocumentRow, Run, WorkRow
from sixsentences_server.core.models import WorkRecord


def _workspace_action_request_context(
    session: Session,
    run_id: int,
    question: str,
) -> str | None:
    """Authorize one direct answer to our own workspace clarification.

    Normal chat history never authorizes a write proposal. The sole exception
    is a server-recorded clarification immediately following an explicit user
    handoff request. Without this narrow bridge, a novice who answers "AI in
    education" after we ask for the topic can never receive the cards they
    already requested. Cancellation language still fails closed.
    """
    if workspace_actions_requested(question):
        return question
    if _WORKSPACE_CONTINUATION_CANCEL.search(question):
        return None
    rows = list(
        session.scalars(
            select(ChatMessageRow)
            .where(ChatMessageRow.run_id == run_id)
            .order_by(ChatMessageRow.id.desc())
            .limit(12)
        ).all()
    )
    meaningful_rows = [
        row
        for row in rows
        if not (row.role == "tool" and (row.payload or {}).get("kind") == "agent_work")
    ]
    if not meaningful_rows or meaningful_rows[0].role != "tool":
        return None
    latest_payload = meaningful_rows[0].payload or {}
    if latest_payload.get("tool") != "clarify":
        return None
    previous_user = next((row for row in meaningful_rows[1:] if row.role == "user"), None)
    if previous_user is None or not workspace_actions_requested(previous_user.content):
        return None
    return f"{previous_user.content}\nUser clarification: {question}"


def _latest_reader_work_id(session: Session, run_id: int) -> str:
    """Resolve "save this" to the newest paper the assistant opened."""
    rows = session.scalars(
        select(ChatMessageRow)
        .where(
            ChatMessageRow.run_id == run_id,
            ChatMessageRow.role == "tool",
            ChatMessageRow.payload["tool"].as_string() == "show_paper",
        )
        .order_by(ChatMessageRow.id.desc())
        .limit(12)
    ).all()
    for row in rows:
        payload = row.payload or {}
        if payload.get("tool") != "show_paper":
            continue
        candidates = [payload.get("work_id"), payload.get("query")]
        candidates.extend(
            result.get("id") or result.get("work_id")
            for result in payload.get("results") or []
            if isinstance(result, dict)
        )
        for candidate in candidates:
            work_id = str(candidate or "")
            if _WORK_ID_IN.fullmatch(work_id):
                return _normalize_work_id(work_id)
    return ""


def _latest_marked_selection(session: Session, run_id: int) -> dict[str, Any] | None:
    """Rehydrate the newest marked passage for a short referential follow-up.

    The message payload deliberately persists the exact quote.  Rehydrating
    the document-owned fields here lets a novice ask "what does this mean?"
    in the next turn without selecting the same passage a second time.
    """
    rows = session.scalars(
        select(ChatMessageRow)
        .where(ChatMessageRow.run_id == run_id, ChatMessageRow.role == "user")
        .order_by(ChatMessageRow.id.desc())
        .limit(8)
    ).all()
    for row in rows:
        payload = row.payload or {}
        marked = payload.get("selection")
        if not isinstance(marked, dict) or not str(marked.get("quote") or "").strip():
            continue
        try:
            document_id = int(marked.get("document_id") or 0)
        except (TypeError, ValueError):
            continue
        document = session.get(DocumentRow, document_id)
        if document is None or document.run_id != run_id or not document.checksum:
            continue
        work = _work_record(session, document.work_id)
        return {
            "document_id": document.id,
            "work_id": document.work_id,
            "title": marked.get("title") or (work.title if work is not None else "Open paper"),
            "page": int(marked.get("page") or 1),
            "quote": str(marked["quote"]),
            "checksum": document.checksum,
        }
    return None


def _latest_discussed_work_id(session: Session, run_id: int) -> str:
    """Resolve pronouns such as 'the paper' across a multi-turn chat."""
    rows = session.scalars(
        select(ChatMessageRow)
        .where(ChatMessageRow.run_id == run_id)
        .order_by(ChatMessageRow.id.desc())
        .limit(30)
    ).all()
    for row in rows:
        if row.role == "user":
            continue
        # Assistant prose often introduces the exact chosen paper as
        # ``[W123...]`` before any reader/tool card exists.  Resolve that
        # explicit mention before generic search-result payloads so novice
        # follow-ups such as "lade das Paper" keep the intended referent.
        mentioned = _WORK_ID_IN.findall(str(row.content or ""))
        if mentioned:
            return _normalize_work_id(str(mentioned[-1]))
        for work_id in reversed([str(item) for item in (row.citations or [])]):
            if _WORK_ID_IN.fullmatch(work_id):
                return _normalize_work_id(work_id)
        payload = row.payload or {}
        explicit = str(payload.get("work_id") or "")
        if _WORK_ID_IN.fullmatch(explicit):
            return _normalize_work_id(explicit)
        for result in payload.get("results") or []:
            candidate = str(result.get("id") or result.get("work_id") or "")
            if _WORK_ID_IN.fullmatch(candidate):
                return _normalize_work_id(candidate)
    return ""


def _requested_reader_work_id(
    session: Session,
    run: Run,
    question: str,
    works: list[WorkRecord],
) -> str:
    """Choose the paper named now, linked now, or discussed most recently."""
    if match := _WORK_ID_IN.search(question):
        return _normalize_work_id(match.group(0))
    for raw_url in _URL_IN_MESSAGE.findall(question):
        if resolved := _work_from_shared_url(raw_url.rstrip(".,);]")):
            if session.get(WorkRow, resolved.id) is None:
                session.add(
                    WorkRow(
                        id=resolved.id,
                        doi=resolved.doi,
                        title=resolved.title,
                        year=resolved.year,
                        payload=resolved.model_dump(mode="json"),
                    )
                )
                session.flush()
            return resolved.id
    tokens = {
        token
        for token in re.findall(r"[a-z0-9]+", question.lower())
        if len(token) >= 4
        and token
        not in {
            "paper",
            "papier",
            "markier",
            "markieren",
            "stellen",
            "wichtigen",
            "show",
            "open",
            "this",
            "that",
            "bitte",
            "schau",
        }
    }
    ranked = sorted(
        works,
        key=lambda work: len(tokens & set(re.findall(r"[a-z0-9]+", work.title.lower()))),
        reverse=True,
    )
    if ranked and tokens & set(re.findall(r"[a-z0-9]+", ranked[0].title.lower())):
        return ranked[0].id
    return _latest_reader_work_id(session, run.id) or _latest_discussed_work_id(session, run.id)
