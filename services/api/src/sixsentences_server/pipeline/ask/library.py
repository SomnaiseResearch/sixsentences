"""Papers from the workspace Library: a request to open one and its attachment to the run."""

import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from sixsentences_server.core.db import DocumentRow, Run, SourceRecordRow, WorkRow

_LIBRARY_LOCATION = re.compile(
    r"\b(?:library|libary|bibliothek|biblothek|papersammlung|quellensammlung)\w*\b",
    re.IGNORECASE,
)
_LIBRARY_PAPER = re.compile(
    r"\b(?:papers?|pdfs?|articles?|documents?|sources?|stud(?:y|ies)|"
    r"paper|artikel|dokumente?|quellen?|studie[n]?)\b",
    re.IGNORECASE,
)
_LIBRARY_OPEN = re.compile(
    r"\b(?:open|show|read|display|öffn|oeffn|zeig|lies|les|anzeig)\w*\b",
    re.IGNORECASE,
)
_LIBRARY_SINGLE_SELECTOR = re.compile(
    r"\b(?:a|an|one|any|some|my|the|ein(?:e[snm]?)?|irgendein\w*|"
    r"mein\w*|egal\s+welch\w*)\b",
    re.IGNORECASE,
)


def _library_paper_request(question: str) -> bool:
    """Recognise a request to open a stored paper, not the Library page.

    This distinction is deliberately deterministic. Routing “open any paper
    from my Library” through scholarly search both ignores the user's own
    workspace and produces nonsensical Boolean queries such as
    ``("open" OR "view") AND "library"``.
    """

    return bool(
        _LIBRARY_LOCATION.search(question)
        and _LIBRARY_PAPER.search(question)
        and _LIBRARY_OPEN.search(question)
        and _LIBRARY_SINGLE_SELECTOR.search(question)
    )


def _library_query_tokens(question: str) -> set[str]:
    ignored = {
        "any",
        "article",
        "bibliothek",
        "biblothek",
        "document",
        "dokument",
        "egal",
        "eine",
        "einen",
        "einer",
        "irgendein",
        "library",
        "libary",
        "meine",
        "meiner",
        "open",
        "paper",
        "quelle",
        "read",
        "show",
        "welches",
        "öffnen",
    }
    return {
        token
        for token in re.findall(r"[a-z0-9äöüß]+", question.casefold())
        if len(token) >= 4 and token not in ignored
    }


def _attach_library_paper(session: Session, run: Run, question: str) -> DocumentRow | None:
    """Attach one org-owned stored paper to this chat without a web search.

    ``DocumentRow.run_id`` predates the shared Library and can reference only
    one run. A lightweight ledger row therefore reuses the content-addressed
    blob and its legal provenance while leaving the original Library record
    untouched.
    """

    candidate_rows = session.execute(
        select(DocumentRow, WorkRow)
        .join(WorkRow, WorkRow.id == DocumentRow.work_id)
        .where(
            DocumentRow.org_id == run.org_id,
            DocumentRow.status == "retrieved",
            DocumentRow.checksum.is_not(None),
        )
        .order_by(DocumentRow.id.desc())
        .limit(100)
    ).all()
    candidates = [(document, work) for document, work in candidate_rows]
    if not candidates:
        return None

    query_tokens = _library_query_tokens(question)

    def score(candidate: tuple[DocumentRow, WorkRow]) -> tuple[int, int]:
        document, work = candidate
        title_tokens = set(re.findall(r"[a-z0-9äöüß]+", work.title.casefold()))
        return (len(query_tokens & title_tokens), document.id)

    selected, _ = max(candidates, key=score)
    existing = session.scalars(
        select(DocumentRow)
        .where(
            DocumentRow.run_id == run.id,
            DocumentRow.checksum == selected.checksum,
            DocumentRow.status == "retrieved",
        )
        .order_by(DocumentRow.id.desc())
    ).first()
    if existing is not None:
        return existing

    attached = DocumentRow(
        org_id=run.org_id,
        run_id=run.id,
        project_id=run.project_id,
        folder=selected.folder,
        work_id=selected.work_id,
        status=selected.status,
        source="library",
        legal_basis=selected.legal_basis,
        license=selected.license,
        version=selected.version,
        url=selected.url,
        content_type=selected.content_type,
        checksum=selected.checksum,
        byte_size=selected.byte_size,
        storage_path=selected.storage_path,
        text_status=selected.text_status,
        reason=selected.reason,
        retrieved_at=selected.retrieved_at,
    )
    session.add(attached)
    existing_source = session.scalar(
        select(SourceRecordRow.id).where(
            SourceRecordRow.run_id == run.id,
            SourceRecordRow.work_id == selected.work_id,
        )
    )
    if existing_source is None:
        session.add(
            SourceRecordRow(
                org_id=run.org_id,
                run_id=run.id,
                work_id=selected.work_id,
                source="library-ask",
                corpus_version=None,
            )
        )
    session.flush()
    return attached
