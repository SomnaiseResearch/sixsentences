"""Count stored files that no database row owns any more.

Every deletion path removes its files after the database change commits, so a
crash, a failed removal or an older release can leave files behind that no
longer belong to anything. They still hold what the user deleted. This audit
counts them by kind without opening them or naming them, so the result can be
shared; files changed during the last hour are skipped because an upload writes
its file before the row that will own it commits.
"""

from __future__ import annotations

import re
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import select

from sixsentences_server.config import Settings
from sixsentences_server.core.db import (
    DocumentRow,
    FigureRow,
    InterviewRow,
    ResearchDatasetRow,
    WriterDocumentRow,
    WriterTemplateRow,
    db_session,
)

RECENT_SECONDS = 3600
_CHECKSUM = re.compile(r"^[0-9a-f]{64}$")
_LEADING_ID = re.compile(r"^(\d+)(?:[.-]|$)")


@dataclass(frozen=True)
class OrphanedFiles:
    """Counts of stored entries without an owning row; no names, no content."""

    document_files: int = 0
    document_bytes: int = 0
    writer_entries: int = 0
    other_entries: int = 0

    @property
    def total(self) -> int:
        return self.document_files + self.writer_entries + self.other_entries


def _settled_size(path: Path, cutoff: float) -> int | None:
    """Return the size of an entry older than the cutoff, or None for a recent or vanished one."""
    try:
        status = path.lstat()
    except FileNotFoundError:
        return None
    return status.st_size if status.st_mtime < cutoff else None


def _entries(directory: Path) -> Iterator[Path]:
    if directory.is_dir():
        yield from directory.iterdir()


def _leading_id(name: str) -> int | None:
    match = _LEADING_ID.match(name)
    return int(match.group(1)) if match else None


def _unowned(directory: Path, owned: set[int], cutoff: float) -> int:
    """Count entries named after a numeric id (``12``, ``12.pdf``, ``12-input.png``) no row owns."""
    count = 0
    for entry in _entries(directory):
        entry_id = _leading_id(entry.name)
        if (
            entry_id is not None
            and entry_id not in owned
            and _settled_size(entry, cutoff) is not None
        ):
            count += 1
    return count


def _document_files(documents_dir: Path, referenced: set[str], cutoff: float) -> tuple[int, int]:
    files = 0
    size = 0
    blobs = [(path, path.name) for path in (documents_dir / "blobs").glob("*/*")]
    texts = [(path, path.name.removesuffix(".txt")) for path in _entries(documents_dir / "text")]
    for path, checksum in blobs + texts:
        if _CHECKSUM.match(checksum) and checksum not in referenced and path.is_file():
            entry_size = _settled_size(path, cutoff)
            if entry_size is not None:
                files += 1
                size += entry_size
    return files, size


def orphaned_files(settings: Settings) -> OrphanedFiles:
    """Count document, manuscript and other stored files whose row is gone."""
    cutoff = time.time() - RECENT_SECONDS
    with db_session() as session:
        referenced = {
            checksum
            for checksum in session.scalars(
                select(DocumentRow.checksum).where(DocumentRow.checksum.is_not(None))
            )
            if checksum
        }
        writers = set(session.scalars(select(WriterDocumentRow.id)))
        templates = set(session.scalars(select(WriterTemplateRow.id)))
        interviews = set(session.scalars(select(InterviewRow.id)))
        figures = set(session.scalars(select(FigureRow.id)))
        datasets = set(session.scalars(select(ResearchDatasetRow.id)))
    data_dir = settings.data_dir
    document_files, document_bytes = _document_files(data_dir / "documents", referenced, cutoff)
    other = (
        _unowned(data_dir / "writer_templates", templates, cutoff)
        + _unowned(data_dir / "interviews", interviews, cutoff)
        + _unowned(data_dir / "figures", figures, cutoff)
        + _unowned(data_dir / "datasets", datasets, cutoff)
        + _unowned(data_dir / "datasets" / "versions", datasets, cutoff)
    )
    return OrphanedFiles(
        document_files=document_files,
        document_bytes=document_bytes,
        writer_entries=_unowned(data_dir / "writer", writers, cutoff),
        other_entries=other,
    )
