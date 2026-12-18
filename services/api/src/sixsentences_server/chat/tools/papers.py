"""Paper steps: ensure a stored document, then show, read, save or cite a paper."""

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sixsentences_server.acquisition.models import AcquisitionStatus
from sixsentences_server.acquisition.pdf import extract_page_texts
from sixsentences_server.acquisition.service import Acquirer, default_acquisition_service
from sixsentences_server.acquisition.store import LocalDocumentStore
from sixsentences_server.acquisition.upload import is_verified_work_id
from sixsentences_server.chat.editing.annotation import _annotate_pages
from sixsentences_server.chat.sources.works import _work_record
from sixsentences_server.chat.types import ToolStep
from sixsentences_server.chat.ui import citation_card
from sixsentences_server.config import get_settings
from sixsentences_server.core.db import DocumentRow, Org, Run
from sixsentences_server.core.entitlements import EntitlementError, check_storage_available
from sixsentences_server.core.models import WorkRecord
from sixsentences_server.llm.pool import LLMPool
from sixsentences_server.reporting.exports import to_bibtex, to_ris


def _ensure_paper_document(
    session: Session,
    run: Run,
    work_id: str,
    acquirer: Acquirer | None = None,
) -> tuple[WorkRecord | None, DocumentRow | None, str | None, bool]:
    """Return one stored OA paper, downloading it once when necessary.

    The boolean reports whether this call created the ledger row. Both the
    reader and Library tools use this single path, so storage limits, legal
    provenance and content-addressed deduplication cannot drift apart.
    """
    work = _work_record(session, work_id)
    if work is None:
        return None, None, "this work is not part of the run", False

    doc = session.scalars(
        select(DocumentRow)
        .where(
            DocumentRow.run_id == run.id,
            DocumentRow.work_id == work_id,
            DocumentRow.status == "retrieved",
            DocumentRow.checksum.is_not(None),
        )
        .order_by(DocumentRow.id.desc())
    ).first()
    if doc is not None:
        return work, doc, None, False

    service = acquirer or default_acquisition_service()
    acquired = service.acquire(work)
    if acquired.status is not AcquisitionStatus.RETRIEVED or not acquired.checksum:
        return (
            work,
            None,
            acquired.reason or "no open-access copy of this paper is available",
            False,
        )
    org = session.get(Org, run.org_id)
    assert org is not None
    try:
        check_storage_available(
            session,
            org,
            acquired.byte_size,
            document_checksum=acquired.checksum,
        )
    except EntitlementError as exc:
        referenced = session.scalar(
            select(DocumentRow.id).where(DocumentRow.checksum == acquired.checksum)
        )
        if referenced is None:
            settings = get_settings()
            (settings.documents_dir / "blobs" / acquired.checksum[:2] / acquired.checksum).unlink(
                missing_ok=True
            )
            (settings.documents_dir / "text" / f"{acquired.checksum}.txt").unlink(missing_ok=True)
        return work, None, str(exc), False
    doc = DocumentRow(
        org_id=run.org_id,
        run_id=run.id,
        work_id=work.id,
        status=acquired.status.value,
        source=acquired.source.value if acquired.source else None,
        legal_basis=acquired.legal_basis.value if acquired.legal_basis else None,
        license=acquired.license,
        version=acquired.version,
        url=acquired.url,
        content_type=acquired.content_type,
        checksum=acquired.checksum,
        byte_size=acquired.byte_size,
        storage_path=acquired.storage_path,
        text_status=acquired.text_status.value,
    )
    session.add(doc)
    session.flush()
    return work, doc, None, True


def _paper_tool_error(
    tool: str,
    work_id: str,
    reason: str,
    work: WorkRecord | None,
    message: str,
) -> tuple[ToolStep, None]:
    lowered = message.casefold()
    if (
        "open-access candidate" in lowered
        or "unpaywall" in lowered
        or "openalex" in lowered
        or "download failed" in lowered
    ):
        message = "no legal open-access full text could be retrieved"
    result = {
        "id": work.id if work else work_id,
        "title": work.title if work else work_id,
        "error": message,
        "publisher_url": (
            work.oa_url or (f"https://doi.org/{work.doi}" if work.doi else None) if work else None
        ),
    }
    return (
        ToolStep(
            tool=tool,
            query=work_id,
            reason=reason,
            results=[result],
            status="failed",
        ),
        None,
    )


def _show_paper_step(
    session: Session,
    run: Run,
    pool: LLMPool,
    work_id: str,
    focus: str,
    reason: str,
    acquirer: Acquirer | None = None,
) -> tuple[ToolStep, dict[str, Any] | None]:
    """Open a work's PDF and attach verified highlights to the split reader."""
    work, doc, error, _ = _ensure_paper_document(session, run, work_id, acquirer)
    if doc is None or work is None:
        return _paper_tool_error(
            "show_paper",
            work_id,
            reason,
            work,
            error or "the paper could not be stored",
        )

    store = LocalDocumentStore(get_settings().documents_dir)
    content = store.get(doc.checksum or "")
    if content is None:
        return _paper_tool_error("show_paper", work_id, reason, work, "the stored file is missing")
    if content[:5] != b"%PDF-":
        return _paper_tool_error(
            "show_paper",
            work_id,
            reason,
            work,
            "the stored full text is not a PDF (XML/HTML source)",
        )
    pages = extract_page_texts(content)
    highlights = _annotate_pages(pool, focus or "the user's question", pages) if pages else []
    result = {
        "id": work.id,
        "title": work.title,
        "document_id": doc.id,
        "page_count": len(pages),
        "highlights": highlights,
    }
    step = ToolStep(tool="show_paper", query=work_id, reason=reason, results=[result])
    panel = {
        "kind": "paper",
        "document_id": doc.id,
        "work_id": work.id,
        "title": work.title,
        "page_count": len(pages),
        "highlights": highlights,
        "legal_basis": doc.legal_basis,
        "license": doc.license,
        "verified": is_verified_work_id(work.id),
    }
    return step, panel


def _read_paper_step(
    session: Session,
    run: Run,
    work_id: str,
    reason: str,
    acquirer: Acquirer | None = None,
) -> tuple[ToolStep, list[str] | None]:
    """Retrieve and parse one legal OA paper without opening the reader.

    ``read_paper`` used to return metadata and an abstract while claiming the
    source had been read. That is especially misleading for comparisons of
    runtime, memory or experimental outcomes. This path shares the same
    acquisition, provenance, storage and entitlement checks as the reader,
    but returns parsed pages for grounded synthesis without generating visual
    highlights.
    """

    work, doc, error, _ = _ensure_paper_document(session, run, work_id, acquirer)
    if doc is None or work is None:
        return _paper_tool_error(
            "read_paper",
            work_id,
            reason,
            work,
            error or "the paper could not be stored",
        )

    store = LocalDocumentStore(get_settings().documents_dir)
    content = store.get(doc.checksum or "")
    if content is None:
        return _paper_tool_error("read_paper", work_id, reason, work, "the stored file is missing")
    if content[:5] != b"%PDF-":
        return _paper_tool_error(
            "read_paper",
            work_id,
            reason,
            work,
            "the stored full text is not a PDF (XML/HTML source)",
        )
    pages = extract_page_texts(content)
    if not pages:
        return _paper_tool_error(
            "read_paper",
            work_id,
            reason,
            work,
            "no readable text could be extracted from the PDF",
        )
    return (
        ToolStep(
            tool="read_paper",
            query=work_id,
            reason=reason,
            results=[
                {
                    "id": work.id,
                    "title": work.title,
                    "document_id": doc.id,
                    "page_count": len(pages),
                    "full_text_available": True,
                }
            ],
        ),
        pages,
    )


def _save_paper_step(
    session: Session,
    run: Run,
    work_id: str,
    reason: str,
    acquirer: Acquirer | None = None,
) -> tuple[ToolStep, dict[str, Any] | None]:
    """Keep a paper in the workspace Library and file it to this project."""
    work, doc, error, created = _ensure_paper_document(session, run, work_id, acquirer)
    if doc is None or work is None:
        return _paper_tool_error(
            "save_paper",
            work_id,
            reason,
            work,
            error or "the paper could not be stored",
        )
    if doc.run_id is not None and doc.checksum:
        library_doc = session.scalar(
            select(DocumentRow)
            .where(
                DocumentRow.org_id == run.org_id,
                DocumentRow.run_id.is_(None),
                DocumentRow.checksum == doc.checksum,
                DocumentRow.storage_path.is_not(None),
            )
            .order_by(DocumentRow.id)
        )
        if library_doc is None:
            library_doc = DocumentRow(
                org_id=doc.org_id,
                run_id=None,
                project_id=doc.project_id,
                folder=doc.folder,
                work_id=doc.work_id,
                status=doc.status,
                source=doc.source,
                legal_basis=doc.legal_basis,
                license=doc.license,
                version=doc.version,
                url=doc.url,
                content_type=doc.content_type,
                checksum=doc.checksum,
                byte_size=doc.byte_size,
                storage_path=doc.storage_path,
                text_status=doc.text_status,
                reason=doc.reason,
                retrieved_at=doc.retrieved_at,
            )
            session.add(library_doc)
            session.flush()
            created = True
        doc = library_doc
    if doc.project_id is None:
        doc.project_id = run.project_id
    result = {
        "id": work.id,
        "title": work.title,
        "document_id": doc.id,
        "project_id": doc.project_id,
        "already_saved": not created,
    }
    step = ToolStep(tool="save_paper", query=work_id, reason=reason, results=[result])
    return step, {
        "kind": "library_save",
        "document_id": doc.id,
        "work_id": work.id,
        "title": work.title,
    }


def _cite_step(
    session: Session,
    run: Run,
    works: list[WorkRecord],
    work_id: str,
    reason: str,
    target: WorkRecord | None = None,
) -> tuple[ToolStep, dict[str, Any]] | None:
    """Build the citation card for one work (fall back to the top source)."""
    if target is None:
        target = next((w for w in works if w.id == work_id), None)
        if target is None and work_id:
            target = _work_record(session, work_id)
        if target is None and works:
            target = works[0]
    if target is None:
        return None
    # web-verified uploads carry a real DOI even though their id stays local
    verified = is_verified_work_id(target.id) or bool(target.doi)
    resource = citation_card(
        target,
        bibtex=to_bibtex([target]),
        ris=to_ris([target]),
        run_id=run.id,
        verified=verified,
    )
    step = ToolStep(
        tool="cite",
        query=target.id,
        reason=reason,
        results=[{"id": target.id, "title": target.title, "verified": verified}],
    )
    return step, resource.payload(size="regular")
