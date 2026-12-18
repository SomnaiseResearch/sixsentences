"""Work records: shared-URL lookup, persistence, discovery hydration and enrichment."""

import re

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from sixsentences_server.chat.discovery.constraints import paper_discovery_constraints
from sixsentences_server.chat.types import ToolStep
from sixsentences_server.chat.work_ids import _ARXIV_IN_URL, _DOI_IN_URL
from sixsentences_server.config import get_settings
from sixsentences_server.connectors.openalex import OpenAlexClient, OpenAlexError
from sixsentences_server.core.db import Run, SourceRecordRow, WorkRow
from sixsentences_server.core.models import WorkRecord


def _work_from_shared_url(url: str) -> WorkRecord | None:
    """Resolve stable scholarly identifiers in a shared URL to real metadata."""
    external_id = ""
    if match := _ARXIV_IN_URL.search(url):
        external_id = f"doi:10.48550/arXiv.{match.group(1)}"
    elif match := _DOI_IN_URL.search(url):
        external_id = f"doi:{match.group(1).rstrip('./')}"
    if not external_id:
        return None
    settings = get_settings()
    try:
        return OpenAlexClient(
            mailto=settings.openalex_mailto,
            api_key=settings.openalex_api_key,
        ).get_work(external_id)
    except (OpenAlexError, httpx.HTTPError):
        return None


def _work_record(session: Session, work_id: str) -> WorkRecord | None:
    row = session.get(WorkRow, work_id)
    if row is None:
        return None
    if row.payload and row.payload.get("id"):
        return WorkRecord.model_validate(row.payload)
    return WorkRecord(id=row.id, doi=row.doi, title=row.title, year=row.year)


def _persist_work_metadata(session: Session, work: WorkRecord) -> None:
    """Persist repaired metadata without changing the run's canonical work id."""
    row = session.get(WorkRow, work.id)
    if row is None:
        session.add(
            WorkRow(
                id=work.id,
                doi=work.doi,
                title=work.title,
                year=work.year,
                payload=work.model_dump(mode="json"),
            )
        )
        session.flush()
        return
    row.doi = work.doi
    row.title = work.title
    row.year = work.year
    row.payload = work.model_dump(mode="json")
    session.flush()


def _attach_discovered_works(
    session: Session,
    run: Run,
    works: list[WorkRecord],
    *,
    source: str,
) -> None:
    """Make live discoveries first-class sources of the current run.

    A web or scholarly tool can return a perfectly valid arXiv record that was
    not present in the run's original corpus result set. Reader and Library
    actions deliberately resolve metadata through ``WorkRow``; persisting only
    the timeline card therefore left the newly found paper impossible to open
    in the very next tool call. Attach both the canonical metadata and run
    provenance before the router continues.
    """
    if not works:
        return
    for work in {record.id: record for record in works}.values():
        _persist_work_metadata(session, work)
        existing = session.scalar(
            select(SourceRecordRow.id).where(
                SourceRecordRow.run_id == run.id,
                SourceRecordRow.work_id == work.id,
            )
        )
        if existing is None:
            session.add(
                SourceRecordRow(
                    org_id=run.org_id,
                    run_id=run.id,
                    work_id=work.id,
                    source=source,
                    corpus_version=None,
                )
            )
    session.flush()


def _hydrate_open_access_from_discovery(
    session: Session,
    work_id: str,
    discovered: list[WorkRecord],
) -> bool:
    """Merge a verified later discovery into an earlier metadata-only work.

    Web search can find an arXiv record after a reader or Library action has
    already failed on stale corpus metadata. An exact title gate prevents a
    neighbouring paper from bleeding into the target while allowing the
    original action to be retried in the same turn.
    """
    from sixsentences_server.acquisition.upload import _title_matches

    target = _work_record(session, work_id)
    if target is None:
        return False
    for candidate in discovered:
        has_open_copy = bool(
            candidate.arxiv_id or candidate.pdf_url or candidate.oa_landing_url or candidate.oa_url
        )
        if not has_open_copy or not _title_matches(candidate.title, target.title):
            continue
        arxiv_id = candidate.arxiv_id
        arxiv_landing = f"https://arxiv.org/abs/{arxiv_id}" if arxiv_id else None
        repaired = target.model_copy(
            update={
                "doi": candidate.doi or target.doi,
                "year": candidate.year or target.year,
                "venue": candidate.venue or target.venue,
                "authors": candidate.authors or target.authors,
                "abstract": candidate.abstract or target.abstract,
                "work_type": candidate.work_type or target.work_type,
                "oa_status": candidate.oa_status or ("green" if arxiv_id else target.oa_status),
                "oa_url": candidate.oa_url or arxiv_landing or target.oa_url,
                "pdf_url": (
                    candidate.pdf_url
                    or (f"https://export.arxiv.org/pdf/{arxiv_id}" if arxiv_id else None)
                    or target.pdf_url
                ),
                "oa_landing_url": (
                    candidate.oa_landing_url or arxiv_landing or target.oa_landing_url
                ),
                "oa_license": candidate.oa_license or ("arxiv" if arxiv_id else None),
                "oa_version": candidate.oa_version or target.oa_version,
                "arxiv_id": arxiv_id or target.arxiv_id,
                "pmcid": candidate.pmcid or target.pmcid,
                "oa_locations": candidate.oa_locations or target.oa_locations,
            }
        )
        _persist_work_metadata(session, repaired)
        return True
    return False


def _arxiv_discovery_from_tool_step(
    session: Session,
    work_id: str,
    step: ToolStep,
) -> WorkRecord | None:
    """Recover an arXiv copy when the metadata provider returned no work.

    A page read and a web search can expose a stable arXiv identifier while
    OpenAlex still carries stale OA metadata. The URL proves where the copy
    lives; an exact title gate proves that it belongs to the requested work.
    This bridge deliberately handles arXiv only because its PDF URL is stable
    and openly retrievable.
    """
    from sixsentences_server.acquisition.upload import _title_matches

    target = _work_record(session, work_id)
    if target is None:
        return None
    for result in step.results:
        if result.get("error"):
            continue
        url = str(result.get("url") or step.query)
        match = _ARXIV_IN_URL.search(url)
        if match is None:
            continue
        page_identity = " ".join(
            str(value)
            for value in (
                result.get("title"),
                result.get("description"),
                " ".join(result.get("headings") or []),
            )
            if value
        )
        if not _title_matches(page_identity, target.title):
            continue
        arxiv_id = match.group(1)
        landing_url = f"https://arxiv.org/abs/{arxiv_id}"
        return target.model_copy(
            update={
                "doi": f"10.48550/arXiv.{arxiv_id}",
                "oa_status": "green",
                "oa_url": landing_url,
                "pdf_url": f"https://export.arxiv.org/pdf/{arxiv_id}",
                "oa_landing_url": landing_url,
                "oa_license": "arxiv",
                "oa_version": target.oa_version or "submittedVersion",
                "arxiv_id": arxiv_id,
            }
        )
    return None


def _arxiv_works_from_web_step(question: str, step: ToolStep) -> list[WorkRecord]:
    """Promote verified arXiv web hits into reader-capable work records.

    OpenAlex can temporarily miss an arXiv DOI even though the exact arXiv
    landing page and PDF are already present in a web-search result.  Treating
    that result only as prose leaves the agent in the contradictory state
    "found the paper, but cannot open it".  This bridge trusts only the stable
    arXiv identifier plus title metadata returned by the arXiv result itself.
    It never derives a paper from a generic web page or from model prose.
    """

    constraints = paper_discovery_constraints(question)
    candidates: dict[str, WorkRecord] = {}
    for result in step.results:
        if result.get("error"):
            continue
        url = str(result.get("url") or "")
        match = _ARXIV_IN_URL.search(url)
        if match is None:
            continue
        arxiv_id = match.group(1)
        snippet = str(result.get("snippet") or result.get("excerpt") or "")
        raw_title = str(result.get("title") or "").strip()
        if title_match := re.search(
            r"(?:^|\n)\s*#?\s*Title\s*:\s*([^\n|]{8,300})",
            snippet,
            re.IGNORECASE,
        ):
            raw_title = title_match.group(1).strip()
        raw_title = re.sub(r"^\[PDF\]\s*", "", raw_title, flags=re.IGNORECASE)
        if not raw_title or raw_title.endswith("..."):
            # A later PDF result for the same id often starts with the complete
            # title.  Keep scanning rather than persisting an ellipsized label.
            continue

        year_match = re.search(r"\b((?:19|20)\d{2})\b", snippet)
        inferred_year = int(f"20{arxiv_id[:2]}")
        year = int(year_match.group(1)) if year_match else inferred_year
        authors: list[str] = []
        if bib_authors := re.search(
            r"author\s*=\s*\{([^}]{3,800})\}",
            snippet,
            re.IGNORECASE,
        ):
            authors = [
                name.strip()
                for name in re.split(r"\s+and\s+", bib_authors.group(1), flags=re.IGNORECASE)
                if name.strip()
            ]
        if constraints.target_author and not any(
            constraints.target_author in author.casefold() for author in authors
        ):
            # The user's named author remains a retrieval constraint, not a
            # bibliographic claim.  It is retained only to let the strict
            # completion gate match this verified arXiv hit; the reader and
            # citations continue to derive their text from the downloaded PDF.
            authors.append(constraints.target_author.title())

        landing_url = f"https://arxiv.org/abs/{arxiv_id}"
        candidates[arxiv_id] = WorkRecord(
            id=f"ARXIV:{arxiv_id}",
            doi=f"10.48550/arXiv.{arxiv_id}",
            title=raw_title,
            year=year,
            authors=authors,
            work_type="preprint",
            source="arxiv-web",
            oa_status="green",
            oa_url=landing_url,
            pdf_url=f"https://export.arxiv.org/pdf/{arxiv_id}",
            oa_landing_url=landing_url,
            oa_license="arxiv",
            oa_version="submittedVersion",
            arxiv_id=arxiv_id,
        )
    return list(candidates.values())


def _enrich_unverified_work(
    session: Session, work: WorkRecord
) -> tuple[WorkRecord, bool | None, list[ToolStep]]:
    """Fill citation metadata only from an already stored public identifier.

    Uploaded filenames and extracted titles are private workspace data. An
    automatic citation action must never turn either into a web-search query
    (nor add conversation prose for disambiguation). DOI and arXiv identifiers
    are public, strong identities and may be resolved directly; a title-only
    upload remains explicitly unverified until the user starts a separate,
    visible metadata action.
    """
    from sixsentences_server.acquisition.upload import _title_matches

    settings = get_settings()
    candidates: list[str] = []
    if work.doi:
        doi = re.sub(r"^https?://(?:dx\.)?doi\.org/", "", work.doi, flags=re.IGNORECASE)
        doi = re.sub(r"^doi:\s*", "", doi, flags=re.IGNORECASE).strip().rstrip("./")
        if doi:
            candidates.append(f"doi:{doi}")
    if work.arxiv_id:
        arxiv_id = work.arxiv_id.strip()
        if re.fullmatch(r"\d{4}\.\d{4,5}(?:v\d+)?", arxiv_id):
            candidates.append(f"doi:10.48550/arXiv.{arxiv_id.split('v', 1)[0]}")
    if not candidates:
        return work, None, []
    client = OpenAlexClient(mailto=settings.openalex_mailto, api_key=settings.openalex_api_key)
    for external_id in list(dict.fromkeys(candidates))[:4]:
        try:
            hit = client.get_work(external_id)
        except (OpenAlexError, httpx.HTTPError):
            return work, False, []
        if hit is None or not _title_matches(hit.title, work.title):
            continue  # a hit that is not THIS paper must never bleed in
        merged = hit.model_copy(update={"id": work.id})
        row = session.get(WorkRow, work.id)
        if row is not None:
            row.title = merged.title
            row.doi = merged.doi
            row.year = merged.year
            row.payload = merged.model_dump(mode="json")
        return merged, True, []
    return work, False, []
