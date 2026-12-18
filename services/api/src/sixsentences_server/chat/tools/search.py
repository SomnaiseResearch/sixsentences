"""Document, library and conversation history search steps."""

import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from sixsentences_server.acquisition.pdf import extract_page_texts
from sixsentences_server.acquisition.store import LocalDocumentStore
from sixsentences_server.chat.sources.works import _work_record
from sixsentences_server.chat.types import ToolStep
from sixsentences_server.config import get_settings
from sixsentences_server.core.db import DocumentRow, Run, WorkRow, run_visible_to_user
from sixsentences_server.core.models import WorkRecord

_LIBRARY_SEARCH_STOPWORDS = {
    "about",
    "article",
    "articles",
    "bibliothek",
    "biblothek",
    "document",
    "documents",
    "dokument",
    "dokumente",
    "der",
    "die",
    "for",
    "für",
    "filter",
    "find",
    "gibt",
    "habe",
    "haben",
    "have",
    "hba",
    "ich",
    "meine",
    "my",
    "oder",
    "library",
    "libary",
    "list",
    "meiner",
    "meinem",
    "meinen",
    "paper",
    "papers",
    "quelle",
    "quellen",
    "search",
    "show",
    "studies",
    "study",
    "such",
    "suche",
    "the",
    "thema",
    "topic",
    "was",
    "welche",
    "welchen",
    "which",
    "what",
    "zum",
}


def _library_search_terms(question: str) -> set[str]:
    """Extract topic terms while discarding the inventory wording itself."""

    terms = {
        token
        for token in re.findall(r"[a-z0-9äöüß]+", question.casefold())
        if (len(token) >= 3 or token in {"ai", "ki"}) and token not in _LIBRARY_SEARCH_STOPWORDS
    }
    if terms & {"llm", "llms"}:
        terms.update({"llm", "llms", "large", "language", "model", "models"})
    if terms & {"ai", "ki"}:
        terms.update({"ai", "artificial", "intelligence", "ki"})
    return terms


def _requested_library_result_count(question: str) -> int:
    """Choose a useful Library result count without a fixed 20-item ceiling.

    Explicit counts remain authoritative. Broad inventory wording gets a
    larger window, while ordinary topical questions stay compact enough to
    read in chat. The upper bound protects the response context; it does not
    limit how many documents may exist in the Library.
    """

    numeric = re.search(
        r"\b(\d{1,3})\b(?=[^.!?\n]{0,64}\b"
        r"(?:paper\w*|stud(?:y|ies|ie|ien)\w*|quell\w*|source\w*)\b)",
        question.casefold(),
    )
    if numeric:
        return max(1, min(200, int(numeric.group(1))))
    if re.search(
        r"\b(?:all(?:e|en|es)?|everything|gesamte\w*|vollständig\w*|"
        r"complete\s+(?:list|inventory)|entire\s+library)\b",
        question,
        re.IGNORECASE,
    ):
        return 200
    if re.search(
        r"\b(?:overview|überblick|ueberblick|inventory|bestand|liste|list)\b",
        question,
        re.IGNORECASE,
    ):
        return 50
    return 20


def _search_documents_step(session: Session, run: Run, query: str, reason: str) -> ToolStep:
    """Exact text search across the run's stored PDFs, page by page — one
    match per page, with enough surrounding text to quote from."""
    step = ToolStep(tool="search_in_document", query=query, reason=reason)
    needle = " ".join(query.split()).lower()
    if not needle:
        return step
    store = LocalDocumentStore(get_settings().documents_dir)
    rows = session.scalars(
        select(DocumentRow)
        .where(
            DocumentRow.run_id == run.id,
            DocumentRow.status == "retrieved",
            DocumentRow.checksum.is_not(None),
        )
        .order_by(DocumentRow.id.desc())
    ).all()
    for row in rows[:4]:  # a chat holds few documents; bound the parse work
        content = store.get(row.checksum or "")
        if content is None or content[:5] != b"%PDF-":
            continue
        work = session.get(WorkRow, row.work_id)
        title = (work.title if work else None) or row.work_id
        for page_no, page in enumerate(extract_page_texts(content), start=1):
            flat = " ".join(page.split())
            hit = flat.lower().find(needle)
            if hit == -1:
                continue
            snippet = flat[max(0, hit - 160) : hit + len(needle) + 160].strip()
            step.results.append(
                {
                    "work_id": row.work_id,
                    "document_id": row.id,
                    "title": title,
                    "page": page_no,
                    "snippet": snippet,
                }
            )
            if len(step.results) >= 8:
                return step
    return step


def _search_library_step(
    session: Session,
    run: Run,
    query: str,
    reason: str,
    *,
    limit: int | None = None,
) -> tuple[ToolStep, list[WorkRecord]]:
    """Search the tenant's stored Library without consulting public indexes."""

    result_limit = _requested_library_result_count(query) if limit is None else limit
    result_limit = max(1, min(result_limit, 200))
    step = ToolStep(tool="search_library", query=query, reason=reason)
    terms = _library_search_terms(query)
    rows = session.execute(
        select(DocumentRow, WorkRow)
        .join(WorkRow, WorkRow.id == DocumentRow.work_id)
        .where(
            DocumentRow.org_id == run.org_id,
            DocumentRow.checksum.is_not(None),
            DocumentRow.storage_path.is_not(None),
        )
        .order_by(DocumentRow.id.desc())
        .limit(2_000)
    ).all()
    seen_checksums: set[str] = set()
    seen_work_ids: set[str] = set()
    ranked: list[tuple[int, int, DocumentRow, WorkRecord]] = []
    for document, work_row in rows:
        checksum = document.checksum or ""
        if checksum in seen_checksums or work_row.id in seen_work_ids:
            continue
        seen_checksums.add(checksum)
        seen_work_ids.add(work_row.id)
        work = _work_record(session, work_row.id)
        if work is None:
            continue
        title = work.title.casefold()
        metadata = " ".join(
            [
                title,
                (work.abstract or "").casefold(),
                (work.venue or "").casefold(),
                " ".join(work.authors).casefold(),
            ]
        )
        title_hits = sum(1 for term in terms if term in title)
        metadata_hits = sum(1 for term in terms if term in metadata)
        score = title_hits * 4 + metadata_hits
        if terms and score == 0:
            continue
        ranked.append((score, document.id, document, work))
    ranked.sort(key=lambda item: (-item[0], -item[1]))
    found: list[WorkRecord] = []
    for _, _, document, work in ranked[:result_limit]:
        found.append(work)
        step.results.append(
            {
                "id": work.id,
                "document_id": document.id,
                "title": work.title,
                "year": work.year,
                "venue": work.venue,
                "project_id": document.project_id,
                "folder": document.folder,
            }
        )
    return step, found


def _recall_history_step(
    session: Session,
    run: Run,
    query: str,
    reason: str,
    *,
    viewer_user_id: int | None,
) -> ToolStep:
    """Search the workspace's own past runs by topic words; an empty query
    recalls the most recent ones. Results become clickable run cards."""
    step = ToolStep(tool="recall_history", query=query, reason=reason)
    terms = [t for t in re.split(r"\W+", query.lower()) if len(t) >= 3][:6]
    rows = session.scalars(
        select(Run)
        .where(Run.org_id == run.org_id, Run.id != run.id)
        .order_by(Run.id.desc())
        .limit(200)
    ).all()
    visible_rows = [row for row in rows if run_visible_to_user(row, viewer_user_id)]
    scored: list[tuple[int, Run]] = []
    for row in visible_rows:
        hay = f"{row.question} {row.title or ''}".lower()
        hits = sum(1 for t in terms if t in hay)
        if terms and hits == 0:
            continue
        scored.append((hits, row))
    scored.sort(key=lambda pair: (-pair[0], -pair[1].id))
    picked = [row for _, row in scored[:6]] or ([] if terms else visible_rows[:6])
    for row in picked:
        prisma = row.prisma or {}
        step.results.append(
            {
                "public_id": row.public_id,
                "question": row.question[:160],
                "title": row.title,
                "status": row.status,
                "mode": (row.config or {}).get("mode", "search"),
                "created_at": row.created_at.isoformat(),
                "included": prisma.get("included"),
            }
        )
    return step
