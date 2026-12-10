"""Answer whether a deployment can do the work it is configured for.

``deploy/community/preflight.sh`` proves a configuration is internally
consistent *before* the stack starts. Nothing answered the question afterwards:
is the database there and migrated, can the service write where it keeps
documents, and can it reach the mail host it was given. An operator found each
of those out through a failed user action.

Two rules shape the output. A feature that is switched off is reported as off
rather than as broken — an empty provider key is a deployment decision, not a
fault. And no configured secret, key fragment or credential is printed, so the
result can be pasted into an issue.
"""

from __future__ import annotations

import shlex
import shutil
import smtplib
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from sqlalchemy import inspect, text
from sqlalchemy.engine import Inspector
from sqlalchemy.exc import SQLAlchemyError

from sixsentences_server.config import Settings, get_settings
from sixsentences_server.core.db import Base, db_session
from sixsentences_server.corpus.duckdb_store import DuckDBCorpus
from sixsentences_server.ops.erasure import pending_cleanup_count
from sixsentences_server.ops.storage_audit import orphaned_files
from sixsentences_server.writer import latex_service

CheckState = Literal["ok", "off", "failed"]
_PROBE_NAME = ".sixsentences-doctor-probe"
_MAIL_TIMEOUT_SECONDS = 10.0


@dataclass(frozen=True)
class Check:
    """One answerable question about this deployment."""

    name: str
    state: CheckState
    detail: str


def _database_check() -> Check:
    """Reachable, and carrying the tables this build expects.

    A table an enabled extension keeps in a schema of its own is looked up in
    that schema and named with it.
    """

    schemas = sorted({table.schema for table in Base.metadata.tables.values() if table.schema})
    try:
        with db_session() as session:
            session.execute(text("SELECT 1"))
            inspector = inspect(session.get_bind())
            present = set(inspector.get_table_names())
            for schema in schemas:
                present.update(f"{schema}.{name}" for name in _schema_tables(inspector, schema))
    except Exception as error:  # noqa: BLE001 - the reason is the answer here
        return Check("database", "failed", f"not reachable: {type(error).__name__}")
    expected = set(Base.metadata.tables)
    missing = sorted(expected - present)
    if missing:
        return Check(
            "database",
            "failed",
            f"{len(missing)} of {len(expected)} tables are missing, starting with"
            f" {missing[0]!r}; run the migrations",
        )
    return Check("database", "ok", f"reachable with all {len(expected)} tables")


def _schema_tables(inspector: Inspector, schema: str) -> list[str]:
    """The tables of one schema; a schema the database does not have holds none."""

    try:
        return inspector.get_table_names(schema=schema)
    except SQLAlchemyError:
        return []


def _storage_check(data_dir: Path) -> Check:
    """Writable, because every upload and figure lands here."""

    probe = data_dir / _PROBE_NAME
    try:
        data_dir.mkdir(parents=True, exist_ok=True)
        probe.write_bytes(b"doctor")
        probe.unlink()
    except OSError as error:
        return Check("storage", "failed", f"not writable: {error.strerror or 'unknown error'}")
    return Check("storage", "ok", "writable")


def _stored_files_check(settings: Settings) -> Check:
    """Deleted records whose files are still on disk, and erasures that could not remove theirs."""

    try:
        pending = pending_cleanup_count(settings)
        orphans = orphaned_files(settings)
    except Exception as error:  # noqa: BLE001 - the reason is the answer here
        return Check("stored files", "failed", f"could not be counted: {type(error).__name__}")
    if not pending and not orphans.total:
        return Check("stored files", "ok", "every stored file belongs to a record")
    problems = []
    if pending:
        problems.append(
            f"{pending} erasure(s) could not remove their files;"
            " run 'six-community-erasure retry-cleanup'"
        )
    if orphans.document_files:
        megabytes = orphans.document_bytes / 1_000_000
        problems.append(
            f"{orphans.document_files} document file(s) ({megabytes:.1f} MB) belong to no document"
        )
    if orphans.writer_entries:
        problems.append(
            f"{orphans.writer_entries} manuscript file(s) or folder(s) belong to no manuscript"
        )
    if orphans.other_entries:
        problems.append(f"{orphans.other_entries} other stored file(s) belong to no record")
    return Check("stored files", "failed", "; ".join(problems))


def _mail_check(settings: Settings) -> Check:
    """Reachable when configured; registration depends on it."""

    if not settings.smtp_host.strip():
        return Check(
            "mail",
            "off",
            "no SMTP host configured; public registration and verification stay unavailable",
        )
    try:
        with smtplib.SMTP(
            settings.smtp_host, settings.smtp_port, timeout=_MAIL_TIMEOUT_SECONDS
        ) as client:
            client.ehlo()
            if settings.smtp_starttls:
                client.starttls()
                client.ehlo()
    except (OSError, smtplib.SMTPException) as error:
        # The host is part of the configuration the operator wrote; the
        # credentials are not, and are never sent by this check.
        return Check(
            "mail",
            "failed",
            f"{settings.smtp_host}:{settings.smtp_port} did not accept a session:"
            f" {type(error).__name__}",
        )
    return Check("mail", "ok", f"{settings.smtp_host}:{settings.smtp_port} accepted a session")


def _latex_check(settings: Settings) -> Check:
    """Report what compiles manuscripts: the LaTeX service, a local engine, or nothing."""
    service_url = settings.latex_service_url.strip()
    if service_url:
        problem = latex_service.service_ready(service_url)
        if problem is None:
            return Check("LaTeX", "ok", "the LaTeX service compiles manuscripts")
        return Check("LaTeX", "failed", f"the LaTeX service is {problem}")
    engine = shlex.split(settings.tectonic_cmd)[:1]
    if engine and shutil.which(engine[0]):
        return Check("LaTeX", "ok", "manuscripts compile with the local engine")
    return Check("LaTeX", "off", "no LaTeX service or local engine; manuscripts cannot compile")


def _literature_search_check(settings: Settings) -> Check:
    """Report which index systematic searches use: a snapshot, live OpenAlex, or none."""
    try:
        snapshot = DuckDBCorpus(settings.corpus_dir)
        if snapshot.exists():
            return Check(
                "literature search",
                "ok",
                f"searches the installed corpus snapshot {snapshot.version().version}",
            )
    except Exception as error:  # noqa: BLE001 - a broken snapshot is reported, not raised
        return Check(
            "literature search",
            "failed",
            f"the corpus snapshot could not be read: {type(error).__name__}",
        )
    if settings.openalex_api_key.strip():
        return Check(
            "literature search",
            "ok",
            "searches OpenAlex live; a corpus snapshot would make searches replayable",
        )
    return Check(
        "literature search",
        "off",
        "needs SIX_OPENALEX_API_KEY (free) or a corpus snapshot; "
        "searches fail once the shared keyless OpenAlex budget is spent",
    )


def _provider_checks(settings: Settings) -> list[Check]:
    """Report what each optional integration would do, never its credential."""

    if not settings.pubmed_enabled:
        pubmed = Check("PubMed", "off", "disabled; no scholarly query is sent to NCBI")
    elif settings.pubmed_ready:
        pubmed = Check(
            "PubMed",
            "ok",
            "enabled; translated scholarly queries are sent to NCBI",
        )
    else:
        pubmed = Check(
            "PubMed",
            "failed",
            "enabled but the NCBI contact email or optional API key is invalid",
        )

    return [
        Check(
            "AI models",
            "ok" if settings.gemini_enabled else "off",
            "Gemini answers questions, screens records and drafts text"
            if settings.gemini_enabled
            else "needs SIX_GEMINI_API_KEY and SIX_GEMINI_DATA_PROCESSING_CONFIRMED=true; "
            "questions, screening and writing help stay unavailable",
        ),
        _literature_search_check(settings),
        Check(
            "metadata",
            "ok" if settings.openalex_mailto.strip() else "off",
            "scholarly metadata identifies this deployment by contact address"
            if settings.openalex_mailto.strip()
            else "no contact address; scholarly metadata calls stay unidentified",
        ),
        Check(
            "web search",
            "ok" if settings.websearch_enabled else "off",
            "enabled"
            if settings.websearch_enabled
            else "needs a provider key and the data-processing confirmation",
        ),
        pubmed,
        Check(
            "speech",
            "ok" if settings.gemini_enabled else "off",
            "enabled"
            if settings.gemini_enabled
            else "needs a provider key and the data-processing confirmation",
        ),
        Check(
            "public spoken interviews",
            "ok" if settings.public_gemini_live_enabled else "off",
            "enabled"
            if settings.public_gemini_live_enabled
            else "needs speech processing and the explicit release gate",
        ),
        Check(
            "public registration",
            "ok" if settings.self_signup else "off",
            "open"
            if settings.self_signup
            else "closed; create accounts with 'six-community auth create-owner'",
        ),
    ]


def run_doctor(settings: Settings | None = None) -> list[Check]:
    """Return one check per answerable question, in the order an operator reads."""

    active = settings or get_settings()
    return [
        _database_check(),
        _storage_check(active.data_dir),
        _stored_files_check(active),
        _mail_check(active),
        _latex_check(active),
        *_provider_checks(active),
    ]


def failed(checks: list[Check]) -> list[Check]:
    """Return only the checks that name a problem to fix."""

    return [check for check in checks if check.state == "failed"]
