"""Evidence texts, missing-evidence notes and full-text context for the answer."""

import json
import re
from collections.abc import Sequence
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sixsentences_server.acquisition.pdf import extract_page_texts
from sixsentences_server.acquisition.store import LocalDocumentStore
from sixsentences_server.chat.editing.annotation import _locate_quote, _norm_ws
from sixsentences_server.chat.sources.web_pages import _page_domain, _web_citation_key
from sixsentences_server.chat.sources.works import _work_record
from sixsentences_server.chat.tools.quick_research import _EVIDENCE_SEARCH_TOOLS
from sixsentences_server.chat.types import ToolStep
from sixsentences_server.config import get_settings
from sixsentences_server.core.db import DocumentRow, Run
from sixsentences_server.core.models import WorkRecord


def _missing_evidence_note(steps: Sequence[ToolStep]) -> str:
    """Tell the answer how an information request ended without any evidence.

    A search that could not run is a different outcome from a search that
    found nothing, and the answer must name the right one. Without this note
    the general product voice reports "no matching papers" even when the
    index was unreachable. Neither outcome may be filled with general
    knowledge presented as sourced.
    """

    searches = [step for step in steps if step.tool in _EVIDENCE_SEARCH_TOOLS]
    if not searches:
        return ""
    unsourced = (
        "Do not present general knowledge as if it came from sources: cite nothing and "
        "never imply that a source says something."
    )
    if all(step.status == "failed" for step in searches):
        return (
            "Search outcome for this question: the search could not be completed in this "
            "turn, so no sources are available. Say plainly that the sources could not be "
            "searched right now and suggest trying again shortly. Do not say that no "
            "matching papers exist and do not name technical causes. " + unsourced
        )
    return (
        "Search outcome for this question: the search ran but returned no relevant "
        "sources. Say plainly that no matching sources turned up and suggest a sharper or "
        "broader phrasing. " + unsourced
    )


def _render_web_findings(steps: list[ToolStep]) -> str:
    lines: list[str] = []
    for step in steps:
        if step.tool != "web_search" or step.status == "failed":
            continue
        for item in step.results:
            if item.get("error") or not all(item.get(key) for key in ("title", "domain", "url")):
                continue
            lines.append(
                f"- [{_web_citation_key(item['url'])}] {item['title']} "
                f"({item['domain']}) {item['url']}\n  "
                + (
                    str(item.get("snippet") or "").strip()
                    or "[Discovery metadata only: no source passage was returned. "
                    "The title and URL do not establish factual claims.]"
                )
            )
    return "\n".join(lines)


def _web_evidence_texts(steps: list[ToolStep]) -> dict[str, str]:
    """Keep verifier evidence bound to one exact page, not a shared hostname.

    A legacy domain citation is accepted only when its observations do not
    refer to multiple URLs. Two official reference pages on the same domain
    must never lend one another evidence merely because the host matches.
    """
    sections: dict[str, list[str]] = {}
    legacy_sections: dict[str, list[str]] = {}
    domain_urls: dict[str, set[str]] = {}
    for step in steps:
        if step.tool not in {"web_search", "read_webpage"} or step.status == "failed":
            continue
        for item in step.results:
            if item.get("error"):
                continue
            url = str(item.get("url") or "").strip()
            domain = str(item.get("domain") or "").strip().lower()
            if not domain and url:
                domain = _page_domain(url).strip().lower()
            if not domain and not url:
                continue
            text_parts = [
                str(item.get("title") or "").strip(),
                str(item.get("description") or "").strip(),
                str(item.get("snippet") or "").strip(),
                str(item.get("excerpt") or "").strip(),
            ]
            text = "\n".join(part for part in text_parts if part)
            if url:
                key = _web_citation_key(url)
                if text and text not in sections.setdefault(key, []):
                    sections[key].append(text)
            if domain:
                if url:
                    domain_urls.setdefault(domain, set()).add(url)
                if text and text not in legacy_sections.setdefault(domain, []):
                    legacy_sections[domain].append(text)
    for domain, parts in legacy_sections.items():
        if len(domain_urls.get(domain, set())) <= 1:
            sections[domain] = parts
    return {key: "\n\n".join(parts)[:16_000] for key, parts in sections.items() if parts}


def _evidence_texts(session: Session, run_id: int, works: list[WorkRecord]) -> dict[str, str]:
    """Evidence for the claim firewall: the acquired FULL TEXT when available,
    else the work's title + abstract. Verifying claims against the real paper —
    not just the abstract — is what makes the firewall bite (the benchmark showed
    half of a chat answer's cited claims failed abstract-only verification)."""
    parsed: dict[str, str] = {}
    for row in session.scalars(
        select(DocumentRow).where(
            DocumentRow.run_id == run_id,
            DocumentRow.status == "retrieved",
            DocumentRow.text_status == "parsed",
        )
    ).all():
        if row.checksum:
            parsed[row.work_id] = row.checksum
    store = LocalDocumentStore(get_settings().documents_dir)
    evidence: dict[str, str] = {}
    for work in works:
        checksum = parsed.get(work.id)
        full_text = store.get_text(checksum) if checksum else None
        evidence[work.id] = full_text or f"{work.title}. {work.abstract or ''}"
    return evidence


# full-text prompt context for the paper(s) under discussion: an uploaded or
# marked paper cannot be discussed from a 600-char abstract, so its stored
# pages are inlined (focus page first) until the budget is spent
_DOC_CONTEXT_CHARS = 22_000
_DOC_PAGE_CHARS = 2_400
_DOC_MAX_DOCS = 2

_EVIDENCE_INSTRUCTION = (
    "\n\nAfter your answer, add ONE final line: SOURCES: followed by a JSON "
    'array of 1 to 4 objects {"work_id": "<provided source id>", "page": <page number>, '
    '"quote": "<a verbatim 8-30 word substring copied exactly from that page '
    'of the full text above>"} pointing at the passages your answer rests '
    "on. Quotes must come from the full-text pages shown above, never from "
    "abstracts. No text after that line."
)

_SOURCES_TAIL = re.compile(r"\n\s*SOURCES:\s*(\[.*?\])\s*$", re.DOTALL)


def _discussion_documents(
    session: Session,
    run: Run,
    selection: dict[str, Any] | None,
    relevant_work_ids: list[str] | None = None,
) -> list[tuple[str, int, str, list[str], int | None]]:
    """(work_id, document_id, title, pages, focus_page) of the papers whose
    full text belongs in the answer prompt: the marked paper first, then
    question-relevant acquired or uploaded papers."""
    rows: list[tuple[DocumentRow, int | None]] = []
    if selection and selection.get("checksum") and selection.get("document_id"):
        doc = session.get(DocumentRow, int(selection["document_id"]))
        if doc is not None and doc.run_id == run.id and doc.org_id == run.org_id and doc.checksum:
            try:
                focus = int(selection.get("page") or 0) or None
            except (TypeError, ValueError):
                focus = None
            rows.append((doc, focus))
    relevant_ids = list(dict.fromkeys(relevant_work_ids or []))
    if relevant_ids:
        relevant_docs = session.scalars(
            select(DocumentRow)
            .where(
                DocumentRow.run_id == run.id,
                DocumentRow.org_id == run.org_id,
                DocumentRow.status == "retrieved",
                DocumentRow.checksum.is_not(None),
                DocumentRow.work_id.in_(relevant_ids),
            )
            .order_by(DocumentRow.id.desc())
        ).all()
        by_work: dict[str, DocumentRow] = {}
        for doc in relevant_docs:
            by_work.setdefault(doc.work_id, doc)
        for work_id in relevant_ids:
            if len(rows) >= _DOC_MAX_DOCS:
                break
            doc = by_work.get(work_id)
            if doc is None or any(existing.id == doc.id for existing, _ in rows):
                continue
            rows.append((doc, None))
    uploads = session.scalars(
        select(DocumentRow)
        .where(
            DocumentRow.run_id == run.id,
            DocumentRow.org_id == run.org_id,
            DocumentRow.status == "retrieved",
            DocumentRow.legal_basis == "user_upload",
            DocumentRow.checksum.is_not(None),
        )
        .order_by(DocumentRow.id.desc())
    ).all()
    for doc in uploads:
        if len(rows) >= _DOC_MAX_DOCS:
            break
        if any(existing.id == doc.id for existing, _ in rows):
            continue
        rows.append((doc, None))
    store = LocalDocumentStore(get_settings().documents_dir)
    out: list[tuple[str, int, str, list[str], int | None]] = []
    for doc, focus in rows:
        content = store.get(doc.checksum or "")
        if content is None or content[:5] != b"%PDF-":
            continue
        pages = extract_page_texts(content)
        if not pages:
            continue
        work = _work_record(session, doc.work_id)
        title = work.title if work else "Attached document"
        out.append((doc.work_id, doc.id, title, pages, focus))
    return out


def _full_text_block(
    work_id: str,
    title: str,
    pages: list[str],
    *,
    focus_page: int | None,
    budget: int,
) -> str:
    """Render a paper's pages for the prompt: the focus page and its
    neighbours enter first, then the paper front to back until the budget is
    spent; the output stays in reading order."""
    order: list[int] = []
    if focus_page:
        order += [focus_page, focus_page - 1, focus_page + 1]
    order += list(range(1, len(pages) + 1))
    chosen: dict[int, str] = {}
    remaining = budget
    for number in order:
        if number < 1 or number > len(pages) or number in chosen:
            continue
        text = pages[number - 1][:_DOC_PAGE_CHARS].strip()
        if not text:
            continue
        if chosen and remaining - len(text) < 0:
            break
        chosen[number] = text
        remaining -= len(text)
    body = "\n".join(f"[page {number}] {chosen[number]}" for number in sorted(chosen))
    scope = (
        "full text"
        if len(chosen) == len(pages)
        else f"pages {', '.join(str(n) for n in sorted(chosen))} of {len(pages)}"
    )
    return (
        f"Attached paper [{work_id}] {title} ({scope}; ground your answer in "
        f"it and name page numbers):\n{body}"
    )


def _split_evidence(
    raw_text: str, evidence_docs: dict[str, tuple[int, list[str]]]
) -> tuple[str, list[dict[str, Any]]]:
    """Strip the SOURCES: tail line and verify each pointer against the real
    page text — a passage reference that is not literally in the paper never
    reaches the user."""
    match = _SOURCES_TAIL.search(raw_text)
    if not match:
        return raw_text, []
    body = raw_text[: match.start()].rstrip()
    try:
        items = json.loads(match.group(1))
    except ValueError:
        return body, []
    if not isinstance(items, list):
        return body, []
    evidence: list[dict[str, Any]] = []
    seen: set[tuple[int, str]] = set()
    for item in items[:4]:
        if not isinstance(item, dict):
            continue
        work_id = str(item.get("work_id", "")).strip()
        doc = evidence_docs.get(work_id)
        if doc is None:
            continue
        document_id, pages = doc
        try:
            page = int(item.get("page", 0))
        except (TypeError, ValueError):
            continue
        quote = str(item.get("quote", "")).strip()
        if not (1 <= page <= len(pages)) or len(quote) < 12:
            continue
        located = _locate_quote(quote, pages, page)
        if located is None:
            continue
        key = (located, _norm_ws(quote))
        if key in seen:
            continue
        seen.add(key)
        evidence.append(
            {
                "work_id": work_id,
                "document_id": document_id,
                "page": located,
                "quote": quote,
            }
        )
    return body, evidence
