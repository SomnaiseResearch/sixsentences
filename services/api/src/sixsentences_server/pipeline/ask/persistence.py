"""Run state and records of an ask: cancellation, the finalization lock and its sources."""

from sqlalchemy import select
from sqlalchemy.orm import Session

from sixsentences_server.core.db import Run, SourceRecordRow, WorkRow
from sixsentences_server.core.models import RunStatus, WorkRecord
from sixsentences_server.llm.base import LLMCancelledError
from sixsentences_server.pipeline.run import _existing_source_keys, _upsert_work_values


def _run_was_cancelled(session: Session, run: Run) -> bool:
    """Reload the persisted status before another provider call or write."""

    session.refresh(run, attribute_names=["status"])
    return run.status == RunStatus.CANCELLED


def _lock_ask_for_finalization(session: Session, run: Run) -> None:
    """Fence cancellation before the final answer and charge are committed.

    Quick Answer persists progress events throughout the run.  Cancellation
    can therefore be committed by another request while this worker still
    holds an older ``Run`` instance.  Locking and re-reading the row here keeps
    a late worker from overwriting ``cancelled`` with ``completed`` or saving a
    stale answer after the user pressed Stop.
    """

    persisted_status = session.scalar(select(Run.status).where(Run.id == run.id).with_for_update())
    if persisted_status is None or persisted_status == RunStatus.CANCELLED:
        raise LLMCancelledError("quick answer cancelled before finalization")
    session.refresh(run, attribute_names=["status"])


def _persist_ask_sources(
    session: Session,
    run: Run,
    records: list[WorkRecord],
    *,
    attached_ids: set[str],
) -> None:
    """Persist retrieved works before their run provenance rows.

    PostgreSQL enforces the ``source_records.work_id`` foreign key immediately.
    A query inside the old per-record loop could trigger an autoflush after a
    child row had been staged but before the next parent was written. Bulk
    parent upserts make the ordering explicit and remain safe when two workers
    discover the same OpenAlex work concurrently.
    """

    unique_records = {record.id: record for record in records}
    if not unique_records:
        return

    values = [
        {
            "id": record.id,
            "doi": record.doi,
            "title": record.title,
            "year": record.year,
            "payload": record.model_dump(mode="json"),
        }
        for record in unique_records.values()
    ]
    dialect = session.get_bind().dialect.name
    if dialect in {"postgresql", "sqlite"}:
        _upsert_work_values(session, values)
    else:  # pragma: no cover - supported deployments use PostgreSQL/SQLite
        existing_ids = set(
            session.scalars(select(WorkRow.id).where(WorkRow.id.in_(unique_records))).all()
        )
        session.add_all(
            WorkRow(
                id=record.id,
                doi=record.doi,
                title=record.title,
                year=record.year,
                payload=record.model_dump(mode="json"),
            )
            for record in unique_records.values()
            if record.id not in existing_ids
        )
    session.flush()  # parent rows must exist before provenance is staged

    source_ids = set(unique_records) - attached_ids
    if not source_ids:
        return
    existing_sources = _existing_source_keys(
        session,
        run_id=run.id,
        record_ids=source_ids,
    )
    session.add_all(
        SourceRecordRow(
            org_id=run.org_id,
            run_id=run.id,
            work_id=record_id,
            source=f"{unique_records[record_id].source}-ask",
            corpus_version=None,
        )
        for record_id in source_ids
        if (record_id, f"{unique_records[record_id].source}-ask") not in existing_sources
    )
    session.flush()
