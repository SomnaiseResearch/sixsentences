"""Verified project context for live answers: summaries of the project's sources."""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sixsentences_server.core.db import (
    InterviewRow,
    LiveCompanionSessionRow,
    Project,
    ReportRow,
    Run,
    WriterDocumentRow,
    WriterSnapshotRow,
)


def _summary_text(value: Any) -> str:
    if isinstance(value, str):
        return value.strip()
    if not isinstance(value, dict):
        return ""
    for key in ("summary", "executive_summary", "overview", "conclusion", "answer"):
        candidate = value.get(key)
        if isinstance(candidate, str) and candidate.strip():
            return candidate.strip()
        if isinstance(candidate, list):
            items = [str(item).strip() for item in candidate if str(item).strip()]
            if items:
                return " ".join(items)
    return ""


def _project_evidence(
    session: Session,
    row: LiveCompanionSessionRow,
) -> list[dict[str, Any]]:
    if row.project_id is None:
        return []
    project = session.get(Project, row.project_id)
    if project is None or project.org_id != row.org_id:
        return []
    evidence: list[dict[str, Any]] = []

    def add(source_type: str, source_id: str, title: str, locator: str, quote: str) -> None:
        cleaned = quote.strip()
        if not cleaned or sum(len(item["quote"]) for item in evidence) >= 8_000:
            return
        evidence.append(
            {
                "type": source_type,
                "id": source_id,
                "title": title,
                "locator": locator,
                "quote": cleaned[:1_500],
            }
        )

    add("project", str(project.id), project.name, "research question", project.question)
    add("project", str(project.id), project.name, "hypothesis", project.hypothesis)
    add("project", str(project.id), project.name, "description", project.description)
    runs = session.scalars(
        select(Run)
        .where(Run.org_id == row.org_id, Run.project_id == project.id)
        .order_by(Run.id.desc())
        .limit(5)
    ).all()
    runs = [
        run
        for run in runs
        if (run.config or {}).get("surface") != "companion_paper"
        or (run.config or {}).get("owner_user_id") == row.user_id
    ]
    for run in runs:
        add(
            "run",
            run.public_id,
            run.title or run.question[:120],
            "research question",
            run.question,
        )
    reports = session.execute(
        select(ReportRow, Run)
        .join(Run, ReportRow.run_id == Run.id)
        .where(ReportRow.org_id == row.org_id, Run.project_id == project.id)
        .order_by(ReportRow.id.desc())
        .limit(3)
    ).all()
    for report, run in reports:
        if (run.config or {}).get("surface") == "companion_paper" and (run.config or {}).get(
            "owner_user_id"
        ) != row.user_id:
            continue
        add(
            "run_report",
            run.public_id,
            run.title or run.question[:120],
            "report summary",
            _summary_text(report.payload),
        )
    interviews = session.scalars(
        select(InterviewRow)
        .where(InterviewRow.org_id == row.org_id, InterviewRow.project_id == project.id)
        .order_by(InterviewRow.id.desc())
        .limit(4)
    ).all()
    for interview in interviews:
        # Voice-study participants approved a bounded interview workflow, not
        # silent secondary reuse in an unrelated live-companion answer. Keep
        # those derived transcripts and analyses out of automatic project
        # context unless a future, explicitly consented cross-context receipt
        # is designed and persisted.
        if interview.kind == "live":
            continue
        add(
            "interview",
            interview.public_id,
            interview.title,
            "analysis summary",
            _summary_text(interview.analysis),
        )
    snapshots = session.execute(
        select(WriterSnapshotRow, WriterDocumentRow)
        .join(WriterDocumentRow, WriterSnapshotRow.document_id == WriterDocumentRow.id)
        .where(
            WriterSnapshotRow.org_id == row.org_id,
            WriterDocumentRow.project_id == project.id,
        )
        .order_by(WriterSnapshotRow.id.desc())
        .limit(4)
    ).all()
    for snapshot, document in snapshots:
        add(
            "manuscript",
            document.public_id,
            document.title,
            "manuscript summary",
            snapshot.semantic_summary,
        )
    return evidence[:16]
