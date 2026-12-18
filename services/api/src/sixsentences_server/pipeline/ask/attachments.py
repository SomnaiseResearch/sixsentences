"""Documents the user attached to the question and their parts of the answer prompt."""

from sqlalchemy import select
from sqlalchemy.orm import Session

from sixsentences_server.acquisition.pdf import extract_page_texts
from sixsentences_server.acquisition.store import LocalDocumentStore
from sixsentences_server.chat.output.evidence import _DOC_CONTEXT_CHARS, _full_text_block
from sixsentences_server.chat.sources.works import _work_record
from sixsentences_server.config import get_settings
from sixsentences_server.core.db import DocumentRow, Run
from sixsentences_server.core.models import WorkRecord

AttachedDocument = tuple[WorkRecord, list[str] | None, str, int]


def _attached_documents(session: Session, run: Run) -> list[AttachedDocument]:
    """The documents the user attached to this question: record, PDF pages, text and row id."""
    attached_rows = session.scalars(
        select(DocumentRow).where(
            DocumentRow.run_id == run.id,
            DocumentRow.status == "retrieved",
            DocumentRow.checksum.is_not(None),
        )
    ).all()
    store = LocalDocumentStore(get_settings().documents_dir)
    attached: list[AttachedDocument] = []
    for row in attached_rows:
        record = _work_record(session, row.work_id)
        if record is None:
            continue
        content = store.get(row.checksum or "")
        pages = (
            extract_page_texts(content) if content is not None and content[:5] == b"%PDF-" else []
        )
        text = store.get_text(row.checksum or "") or record.abstract or ""
        attached.append((record, pages or None, text, row.id))
    return attached


def _attached_parts(
    attached: list[AttachedDocument],
) -> tuple[list[str], dict[str, tuple[int, list[str]]]]:
    """The answer's prompt parts for the attached documents and their pages by work id."""
    parts: list[str] = []
    pages_by_id: dict[str, tuple[int, list[str]]] = {}
    for record, document_pages, text, document_id in attached:
        if document_pages:
            pages_by_id[record.id] = (document_id, document_pages)
            parts.append(
                _full_text_block(
                    record.id,
                    record.title,
                    document_pages,
                    focus_page=None,
                    budget=_DOC_CONTEXT_CHARS // len(attached),
                )
            )
        else:  # non-PDF source (XML/HTML text): a flat excerpt is all there is
            excerpt = " ".join(text.split())[:7000]
            parts.append(
                f"Attached document [{record.id}] (supplied by the user, treat "
                f"it as the primary source): {record.title}\n{excerpt}"
            )
    return parts, pages_by_id
