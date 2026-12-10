"""Verify and replay post-snapshot erasures before restored traffic resumes."""

from __future__ import annotations

import argparse
import hmac
import json
import logging
import os
import secrets
import time
from collections.abc import Callable, Iterable
from dataclasses import replace
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sixsentences_server import extension_hooks, extensions
from sixsentences_server.config import Settings, get_settings
from sixsentences_server.core.db import DocumentRow, Org, User, db_session
from sixsentences_server.ops.erasure_ledger import (
    COMMUNITY_SUBJECTS,
    ErasureEvent,
    ErasureLedgerError,
    email_digest,
    read_events,
    undeclared_vocabulary,
)

logger = logging.getLogger(__name__)

PENDING_CLEANUP_DIRECTORY = "erasure-cleanup-pending"
CLEANUP_ATTEMPTS = 3
CLEANUP_RETRY_SECONDS = 0.2


def _matching_user(session: Session, event: ErasureEvent, settings: Settings) -> User | None:
    """Resolve an old-snapshot subject without trusting a potentially reused ID."""

    if event.user_id is None or event.org_id is None:
        raise RuntimeError("account erasure event is missing its internal identifiers")
    candidate = session.get(User, event.user_id)
    if (
        candidate is not None
        and candidate.org_id == event.org_id
        and email_digest(candidate.email, settings) == event.email_digest
    ):
        return candidate
    matches = [
        user
        for user in session.scalars(select(User).where(User.org_id == event.org_id)).all()
        if email_digest(user.email, settings) == event.email_digest
    ]
    if len(matches) > 1:
        raise RuntimeError(f"erasure event {event.event_id} matched multiple users")
    if matches:
        return matches[0]
    return None


def replay_erasure_events(
    session: Session,
    *,
    settings: Settings,
) -> dict[str, Any]:
    """Idempotently apply the authenticated journal to one isolated restore.

    Events of an extension subject go to the extension that declares it. A
    subject no enabled extension declares stops the replay before it changes
    anything, instead of being skipped. Extension participants erase their rows
    of every workspace and member first, in the same transaction.
    """

    # Imported lazily to avoid loading the FastAPI surface when only verifying
    # a journal and to keep the ledger primitive independent of application DB
    # models. These helpers are the same tested erasure inventory used by the
    # authenticated account endpoint.
    from sixsentences_server.api.platform.privacy import (  # noqa: PLC0415
        _detach_user_for_deletion,
        _purge_workspace_database,
    )

    events = read_events(settings)
    declared = extensions.erasure_subjects()
    unknown = sorted({event.subject for event in events} - {*COMMUNITY_SUBJECTS, *declared})
    if unknown:
        named = ", ".join(repr(subject) for subject in unknown)
        raise ErasureLedgerError(
            f"the erasure journal records the subject {named}, which no enabled extension "
            "declares; nothing was replayed. Enable the extension that wrote it in "
            "SIX_EXTENSIONS and replay again"
        )
    subjects = (*COMMUNITY_SUBJECTS, *declared)
    applied = dict.fromkeys(subjects, 0)
    already_absent = dict.fromkeys(subjects, 0)
    cleanup_checksums: set[str] = set()
    cleanup_artifacts: list[Any] = []
    last_signature = events[-1].signature if events else None

    for event in events:
        if event.subject in declared:
            if extension_hooks.replay_erasure(session, event, settings):
                applied[event.subject] += 1
            else:
                already_absent[event.subject] += 1
            continue
        if event.org_id is None:
            raise RuntimeError(f"erasure event {event.event_id} has no org id")
        org = session.get(Org, event.org_id)
        if org is None:
            already_absent[event.subject] += 1
            continue
        if event.subject == "orphan_workspace":
            expected_digest = email_digest(
                f"orphan-workspace:{event.org_id}",
                settings,
            )
            if not hmac.compare_digest(event.email_digest, expected_digest):
                raise RuntimeError(
                    f"erasure event {event.event_id} orphan identity guard did not match "
                    "restored data"
                )
            if session.scalar(select(User.id).where(User.org_id == event.org_id).limit(1)):
                raise RuntimeError(
                    f"erasure event {event.event_id} targets a workspace with an account"
                )
            extension_hooks.before_erasure(session, "workspace", event.org_id)
            artifacts = _purge_workspace_database(session, event.org_id)
            cleanup_artifacts.append(artifacts)
            applied["orphan_workspace"] += 1
            continue
        user = _matching_user(session, event, settings)
        if user is None:
            raise RuntimeError(
                f"erasure event {event.event_id} identity guard did not match restored data"
            )
        if event.subject == "member":
            extension_hooks.before_erasure(session, "member", user.id)
            removable_checksums = _detach_user_for_deletion(session, user.id)
            session.delete(user)
            session.flush()
            cleanup_checksums.update(removable_checksums)
            applied["member"] += 1
            continue

        extension_hooks.before_erasure(session, "workspace", event.org_id)
        artifacts = _purge_workspace_database(session, event.org_id)
        cleanup_artifacts.append(artifacts)
        applied["workspace"] += 1

    return {
        "format": 1,
        "kind": "erasure_replay",
        "completed_at": datetime.now(UTC).isoformat(),
        "verified_events": len(events),
        "applied": applied,
        "already_absent": already_absent,
        "last_signature": last_signature,
        "contains_user_content": False,
        "passed": True,
        "_cleanup_checksums": sorted(cleanup_checksums),
        "_cleanup_artifacts": cleanup_artifacts,
    }


def cleanup_replayed_erasure_artifacts(report: dict[str, Any], settings: Settings) -> None:
    """Remove replayed files only after the caller commits the DB erasure."""

    from sixsentences_server.api.platform.privacy import (
        _cleanup_workspace_erasure_artifacts,  # noqa: PLC0415
    )
    from sixsentences_server.api.shared.documents import (
        _cleanup_document_checksums,  # noqa: PLC0415
    )

    _cleanup_document_checksums(report.pop("_cleanup_checksums", []), settings)
    for artifacts in report.pop("_cleanup_artifacts", []):
        _cleanup_workspace_erasure_artifacts(artifacts, settings)


def remove_with_retry(remove: Callable[[], None]) -> OSError | None:
    """Run an idempotent file removal, retrying storage errors; return the last one."""

    error: OSError | None = None
    for attempt in range(CLEANUP_ATTEMPTS):
        try:
            remove()
        except OSError as exc:
            error = exc
            if attempt + 1 < CLEANUP_ATTEMPTS:
                time.sleep(CLEANUP_RETRY_SECONDS * (attempt + 1))
        else:
            return None
    return error


def pending_cleanup_directory(settings: Settings) -> Path:
    """Where erasures keep the file removals they could not finish."""

    return settings.resolved_erasure_ledger_path.parent / PENDING_CLEANUP_DIRECTORY


def record_pending_cleanup(
    settings: Settings,
    *,
    org_id: int,
    artifacts: Any = None,
    checksums: Iterable[str] = (),
) -> Path:
    """Durably keep the identifiers a committed erasure still has to remove.

    The record holds ids and checksums only, next to the erasure journal and
    outside /data, so `six-community doctor` reports it and `retry-cleanup`
    finishes it after the storage problem is fixed.
    """

    from sixsentences_server.ops.orphan_workspace_cleanup import (  # noqa: PLC0415
        _artifact_payload,
    )

    now = datetime.now(UTC)
    record = {
        "format": 1,
        "kind": "erasure_cleanup_pending",
        "recorded_at": now.isoformat(),
        "org_id": org_id,
        "artifacts": None if artifacts is None else _artifact_payload(artifacts),
        "checksums": sorted(set(checksums)),
        "contains_user_content": False,
    }
    name = f"{now:%Y%m%dT%H%M%S%fZ}-{org_id}-{secrets.token_hex(4)}.json"
    path = pending_cleanup_directory(settings) / name
    _write_report(path, record)
    return path


def pending_cleanup_count(settings: Settings) -> int:
    """Count erasures whose file removal is still outstanding."""

    directory = pending_cleanup_directory(settings)
    return sum(1 for _ in directory.glob("*.json")) if directory.is_dir() else 0


def _read_pending_cleanup(path: Path) -> tuple[int, Any, list[str]]:
    from sixsentences_server.ops.orphan_workspace_cleanup import (  # noqa: PLC0415
        _artifacts_from_payload,
    )

    record = json.loads(path.read_text(encoding="utf-8"))
    if (
        not isinstance(record, dict)
        or record.get("format") != 1
        or record.get("kind") != "erasure_cleanup_pending"
        or record.get("contains_user_content") is not False
        or type(record.get("org_id")) is not int
        or not isinstance(record.get("checksums"), list)
    ):
        raise RuntimeError(f"invalid pending erasure cleanup {path.name}")
    source = f"pending erasure cleanup {path.name}"
    artifacts = (
        None
        if record.get("artifacts") is None
        else _artifacts_from_payload(record["artifacts"], source=source)
    )
    return record["org_id"], artifacts, [str(value) for value in record["checksums"]]


def _remaining_cleanup_paths(settings: Settings, artifacts: Any, checksums: list[str]) -> int:
    from sixsentences_server.ops.orphan_workspace_cleanup import (  # noqa: PLC0415
        OrphanWorkspacePurge,
        remaining_purged_artifact_count,
    )

    remaining = 0
    candidates = set(checksums)
    if artifacts is not None:
        files_only = replace(artifacts, removable_checksums=())
        remaining += remaining_purged_artifact_count(
            OrphanWorkspacePurge(report={}, artifacts=(files_only,)), settings
        )
        candidates.update(artifacts.removable_checksums)
    if candidates:
        with db_session() as session:
            # A checksum a newer document adopted again is no longer the erasure's to remove.
            adopted = set(
                session.scalars(
                    select(DocumentRow.checksum).where(DocumentRow.checksum.in_(candidates))
                )
            )
        for checksum in candidates - adopted:
            remaining += (settings.documents_dir / "blobs" / checksum[:2] / checksum).exists()
            remaining += (settings.documents_dir / "text" / f"{checksum}.txt").exists()
    return remaining


def _remove_recorded(settings: Settings, artifacts: Any, checksums: list[str]) -> None:
    from sixsentences_server.api.platform.privacy import (  # noqa: PLC0415
        _cleanup_workspace_erasure_artifacts,
    )
    from sixsentences_server.api.shared.documents import (  # noqa: PLC0415
        _cleanup_document_checksums,
    )

    if artifacts is not None:
        _cleanup_workspace_erasure_artifacts(artifacts, settings)
    _cleanup_document_checksums(checksums, settings)


def retry_pending_cleanups(settings: Settings) -> dict[str, Any]:
    """Finish every recorded file removal; a record goes once nothing it names is left."""

    directory = pending_cleanup_directory(settings)
    records = sorted(directory.glob("*.json")) if directory.is_dir() else []
    finished = 0
    for path in records:
        org_id, artifacts, checksums = _read_pending_cleanup(path)
        if artifacts is not None:
            with db_session() as session:
                if session.get(Org, org_id) is not None:
                    raise RuntimeError(f"{path.name} names a workspace that exists")
        if remove_with_retry(partial(_remove_recorded, settings, artifacts, checksums)) is not None:
            continue
        if _remaining_cleanup_paths(settings, artifacts, checksums) == 0:
            path.unlink()
            finished += 1
    still_pending = len(records) - finished
    return {
        "format": 1,
        "kind": "erasure_cleanup_retry",
        "completed_at": datetime.now(UTC).isoformat(),
        "records": len(records),
        "finished": finished,
        "still_pending": still_pending,
        "contains_user_content": False,
        "passed": still_pending == 0,
    }


def verify_erasure_events(settings: Settings) -> dict[str, Any]:
    """Authenticate the whole journal; warn about records a replay could not apply yet."""
    events = read_events(settings)
    subjects, reasons = undeclared_vocabulary(events)
    if subjects or reasons:
        logger.warning(
            "the erasure journal records subjects %s and reasons %s that no enabled extension "
            "declares; replay refuses until the extension that wrote them is enabled in "
            "SIX_EXTENSIONS",
            subjects,
            reasons,
        )
    return {
        "format": 1,
        "kind": "erasure_ledger_verification",
        "verified_at": datetime.now(UTC).isoformat(),
        "verified_events": len(events),
        "last_signature": events[-1].signature if events else None,
        "contains_user_content": False,
        "passed": True,
    }


def _write_report(path: Path, report: dict[str, Any]) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    descriptor = os.open(
        temporary,
        os.O_CREAT | os.O_TRUNC | os.O_WRONLY,
        0o600,
    )
    try:
        encoded = (json.dumps(report, indent=2, sort_keys=True) + "\n").encode()
        remaining = memoryview(encoded)
        while remaining:
            written = os.write(descriptor, remaining)
            if written <= 0:
                raise RuntimeError("short write while recording erasure evidence")
            remaining = remaining[written:]
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
    temporary.replace(path)
    directory = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Verify or replay account erasures")
    subcommands = parser.add_subparsers(dest="command", required=True)
    verify = subcommands.add_parser("verify")
    verify.add_argument("--report", type=Path)
    replay = subcommands.add_parser("replay")
    replay.add_argument("--report", type=Path)
    retry = subcommands.add_parser(
        "retry-cleanup", help="finish the file removal of erasures whose storage failed"
    )
    retry.add_argument("--report", type=Path)
    return parser


def main() -> None:
    args = _parser().parse_args()
    settings = get_settings()
    if args.command == "verify":
        report = verify_erasure_events(settings)
    elif args.command == "retry-cleanup":
        report = retry_pending_cleanups(settings)
    else:
        with db_session() as session:
            report = replay_erasure_events(session, settings=settings)
        cleanup_replayed_erasure_artifacts(report, settings)
    if args.report is not None:
        _write_report(args.report, report)
    print(json.dumps(report, sort_keys=True))
    if not report.get("passed", True):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
