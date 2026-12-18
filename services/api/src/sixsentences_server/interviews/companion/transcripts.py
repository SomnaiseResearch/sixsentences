"""Bounded transcript windows, brainstorm segments and chunks, and ask history."""

from __future__ import annotations

import json

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sixsentences_server.core.db import LiveCompanionAskRow, LiveCompanionSegmentRow
from sixsentences_server.interviews.companion.limits import (
    BRAINSTORM_CHUNK_SEGMENTS,
    BRAINSTORM_MAP_DATA_CHARS,
    BRAINSTORM_MAX_CHUNKS,
    LIVE_ASK_HISTORY_CHARS,
    LIVE_ASK_HISTORY_TURNS,
    LIVE_CONTEXT_CHARS,
    MAX_BRAINSTORM_SEGMENTS,
    MAX_BRAINSTORM_TRANSCRIPT_CHARS,
)
from sixsentences_server.interviews.context import select_transcript_window


def _bounded_segments(
    session: Session,
    session_id: int,
    *,
    through_sequence: int,
    question: str = "",
) -> list[LiveCompanionSegmentRow]:
    """Select evidence across the frozen snapshot, not only its latest minutes."""
    rows = session.scalars(
        select(LiveCompanionSegmentRow)
        .where(
            LiveCompanionSegmentRow.session_id == session_id,
            LiveCompanionSegmentRow.sequence <= through_sequence,
        )
        .order_by(LiveCompanionSegmentRow.sequence)
        .execution_options(yield_per=200)
    )
    return select_transcript_window(
        rows,
        text=lambda row: row.text,
        request=question,
        max_chars=LIVE_CONTEXT_CHARS,
    )


def _brainstorm_segments(
    session: Session,
    session_id: int,
    *,
    through_sequence: int,
) -> list[LiveCompanionSegmentRow]:
    """Load the complete frozen brain dump within its hard ingestion bound."""

    aggregate = session.execute(
        select(
            func.count(LiveCompanionSegmentRow.id),
            func.coalesce(func.sum(func.length(LiveCompanionSegmentRow.text)), 0),
        ).where(
            LiveCompanionSegmentRow.session_id == session_id,
            LiveCompanionSegmentRow.sequence <= through_sequence,
        )
    ).one()
    if int(aggregate[1] or 0) > MAX_BRAINSTORM_TRANSCRIPT_CHARS:
        raise ValueError("brainstorm transcript exceeds its complete-coverage bound")
    if int(aggregate[0] or 0) > MAX_BRAINSTORM_SEGMENTS:
        raise ValueError("brainstorm transcript exceeds its segment bound")
    rows = list(
        session.scalars(
            select(LiveCompanionSegmentRow)
            .where(
                LiveCompanionSegmentRow.session_id == session_id,
                LiveCompanionSegmentRow.sequence <= through_sequence,
            )
            .order_by(LiveCompanionSegmentRow.sequence)
        ).all()
    )
    if len(rows) != int(aggregate[0] or 0):
        raise ValueError("brainstorm transcript changed while freezing its snapshot")
    return rows


def _brainstorm_chunks(
    rows: list[LiveCompanionSegmentRow],
) -> list[list[LiveCompanionSegmentRow]]:
    """Split every frozen segment into deterministic, complete map inputs."""

    chunks: list[list[LiveCompanionSegmentRow]] = []
    current: list[LiveCompanionSegmentRow] = []
    current_chars = 0
    for row in rows:
        row_chars = 1 + len(
            json.dumps(
                {"i": row.client_event_id, "s": row.speaker, "t": row.text},
                ensure_ascii=False,
                separators=(",", ":"),
            )
        )
        if current and (
            current_chars + row_chars > BRAINSTORM_MAP_DATA_CHARS
            or len(current) >= BRAINSTORM_CHUNK_SEGMENTS
        ):
            chunks.append(current)
            current = []
            current_chars = 0
        current.append(row)
        current_chars += row_chars
    if current:
        chunks.append(current)
    if len(chunks) > BRAINSTORM_MAX_CHUNKS:
        raise ValueError("brainstorm transcript requires too many bounded chunks")
    return chunks


def _bounded_ask_history(
    rows_newest_first: list[LiveCompanionAskRow],
    *,
    request: str = "",
) -> list[dict[str, str]]:
    """Retain relevant older questions alongside recent, chronological pairs."""
    pairs: list[list[dict[str, str]]] = []
    for item in reversed(rows_newest_first[:LIVE_ASK_HISTORY_TURNS]):
        pair = [
            {"role": "user", "content": item.question.strip()},
            {"role": "assistant", "content": item.answer.strip()},
        ]
        pair = [message for message in pair if message["content"]]
        if not pair:
            continue
        remaining = LIVE_ASK_HISTORY_CHARS
        bounded_pair: list[dict[str, str]] = []
        for message in pair:
            content = message["content"][:remaining]
            if content:
                bounded_pair.append({**message, "content": content})
                remaining -= len(content)
        pairs.append(bounded_pair)
    selected = select_transcript_window(
        pairs,
        text=lambda pair: "".join(message["content"] for message in pair),
        request=request,
        max_chars=LIVE_ASK_HISTORY_CHARS,
        framing_chars=0,
    )
    return [message for pair in selected for message in pair]
