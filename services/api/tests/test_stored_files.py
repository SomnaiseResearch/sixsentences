"""Deleted records leave no files behind, and what does stay behind is counted."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from sixsentences_server.api.app import create_app
from sixsentences_server.api.platform import privacy
from sixsentences_server.config import Settings
from sixsentences_server.core.auth import provision_owner
from sixsentences_server.core.db import DocumentRow, WorkRow, db_session, init_db
from sixsentences_server.ops import erasure
from sixsentences_server.ops.doctor import _stored_files_check
from sixsentences_server.ops.storage_audit import orphaned_files

PASSWORD = "StoredFilesPassword-42!"


def _owner_client(email: str) -> TestClient:
    client = TestClient(create_app())
    registered = client.post(
        "/auth/register",
        json={"email": email, "password": PASSWORD, "name": "Ada", "org_name": "Files Lab"},
    )
    assert registered.status_code == 201, registered.text
    client.headers["Authorization"] = f"Bearer {registered.json()['token']}"
    return client


def _manuscript_files(settings: Settings, doc_id: int) -> list[Path]:
    writer = settings.data_dir / "writer"
    paths = [
        writer / f"{doc_id}.pdf",
        writer / f"{doc_id}.synctex.gz",
        writer / str(doc_id) / "assets" / "figure.png",
        writer / str(doc_id) / "sources" / "main.tex",
    ]
    for path in paths:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x")
    return paths


def _age(*paths: Path) -> None:
    two_hours_ago = time.time() - 7200
    for path in paths:
        os.utime(path, (two_hours_ago, two_hours_ago))


@pytest.fixture()
def no_retry_delay(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(erasure, "CLEANUP_RETRY_SECONDS", 0.0)


def test_deleting_a_manuscript_removes_its_pdf_synctex_and_folder(
    settings: Settings, corpus: object
) -> None:
    del corpus
    client = _owner_client("manuscript-owner@example.org")
    created = client.post("/writer", json={"title": "Draft", "template": "blank"})
    assert created.status_code == 201, created.text
    doc_id = created.json()["id"]
    paths = _manuscript_files(settings, doc_id)

    deleted = client.delete(f"/writer/{doc_id}")

    assert deleted.status_code == 200, deleted.text
    assert [path for path in paths if path.exists()] == []
    assert not (settings.data_dir / "writer" / str(doc_id)).exists()


def test_a_transient_storage_error_during_erasure_is_retried(
    settings: Settings, corpus: object, monkeypatch: pytest.MonkeyPatch, no_retry_delay: None
) -> None:
    del corpus
    client = _owner_client("retry-owner@example.org")
    calls: list[int] = []
    original = privacy._cleanup_workspace_erasure_artifacts

    def flaky(artifacts: privacy._WorkspaceErasureArtifacts) -> None:
        calls.append(1)
        if len(calls) == 1:
            raise OSError("storage briefly unavailable")
        original(artifacts)

    monkeypatch.setattr(privacy, "_cleanup_workspace_erasure_artifacts", flaky)

    deleted = client.request("DELETE", "/auth/account", json={"password": PASSWORD})

    assert deleted.json() == {"deleted": "workspace", "storage_cleanup": "complete"}
    assert len(calls) == 2
    assert erasure.pending_cleanup_count(settings) == 0


def test_a_failed_erasure_cleanup_is_recorded_reported_and_finished_later(
    settings: Settings, corpus: object, monkeypatch: pytest.MonkeyPatch, no_retry_delay: None
) -> None:
    del corpus
    email = "stuck-owner@example.org"
    client = _owner_client(email)
    created = client.post("/writer", json={"title": "Private draft", "template": "blank"})
    assert created.status_code == 201, created.text
    doc_id = created.json()["id"]
    paths = _manuscript_files(settings, doc_id)

    original = privacy._cleanup_workspace_erasure_artifacts

    def broken(artifacts: privacy._WorkspaceErasureArtifacts) -> None:
        raise OSError("storage unavailable")

    monkeypatch.setattr(privacy, "_cleanup_workspace_erasure_artifacts", broken)
    deleted = client.request("DELETE", "/auth/account", json={"password": PASSWORD})

    assert deleted.status_code == 500
    assert "operator attention" in deleted.json()["detail"]
    assert erasure.pending_cleanup_count(settings) == 1
    record = next(erasure.pending_cleanup_directory(settings).glob("*.json"))
    raw = record.read_text(encoding="utf-8")
    assert email not in raw and PASSWORD not in raw and "Private draft" not in raw
    assert json.loads(raw)["contains_user_content"] is False
    assert all(path.exists() for path in paths)
    check = _stored_files_check(settings)
    assert check.state == "failed"
    assert "six-community-erasure retry-cleanup" in check.detail

    monkeypatch.setattr(privacy, "_cleanup_workspace_erasure_artifacts", original)
    report = erasure.retry_pending_cleanups(settings)

    assert report["passed"] is True and report["finished"] == 1
    assert erasure.pending_cleanup_count(settings) == 0
    assert [path for path in paths if path.exists()] == []
    assert _stored_files_check(settings).state == "ok"


def test_retry_keeps_a_record_while_its_files_cannot_be_removed(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, no_retry_delay: None
) -> None:
    init_db()
    with db_session() as session:
        owner = provision_owner(session, "kept@example.org", PASSWORD, "Kept Lab")
        org_id = owner.org_id
    checksum = "c" * 64
    blob = settings.documents_dir / "blobs" / checksum[:2] / checksum
    blob.parent.mkdir(parents=True)
    blob.write_bytes(b"%PDF")
    erasure.record_pending_cleanup(settings, org_id=org_id, checksums={checksum})

    def broken(checksums: object, settings: object = None) -> None:
        raise OSError("storage unavailable")

    monkeypatch.setattr(
        "sixsentences_server.api.shared.documents._cleanup_document_checksums", broken
    )
    report = erasure.retry_pending_cleanups(settings)

    assert report == {**report, "records": 1, "finished": 0, "still_pending": 1, "passed": False}
    assert erasure.pending_cleanup_count(settings) == 1
    assert blob.exists()


def test_the_doctor_counts_files_no_record_owns(settings: Settings) -> None:
    init_db()
    with db_session() as session:
        owner = provision_owner(session, "counted@example.org", PASSWORD, "Counted Lab")
        session.add(WorkRow(id="W-counted", title="Kept paper"))
        session.flush()
        kept = "a" * 64
        session.add(
            DocumentRow(org_id=owner.org_id, work_id="W-counted", status="retrieved", checksum=kept)
        )
    lost = "b" * 64
    recent = "d" * 64
    documents = settings.documents_dir
    files = {
        "kept blob": documents / "blobs" / kept[:2] / kept,
        "kept text": documents / "text" / f"{kept}.txt",
        "lost blob": documents / "blobs" / lost[:2] / lost,
        "lost text": documents / "text" / f"{lost}.txt",
        "recent blob": documents / "blobs" / recent[:2] / recent,
        "lost synctex": settings.data_dir / "writer" / "907.synctex.gz",
        "lost interview audio": settings.data_dir / "interviews" / "905" / "audio.webm",
        "unrelated": settings.data_dir / "writer" / "notes.txt",
    }
    for path in files.values():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"12345")
    empty_folder = settings.data_dir / "writer" / "906"
    empty_folder.mkdir(parents=True)
    _age(*(path for name, path in files.items() if name != "recent blob"))
    _age(empty_folder, settings.data_dir / "interviews" / "905")

    counted = orphaned_files(settings)

    assert counted.document_files == 2 and counted.document_bytes == 10
    assert counted.writer_entries == 2
    assert counted.other_entries == 1
    check = _stored_files_check(settings)
    assert check.state == "failed"
    assert "2 document file(s)" in check.detail and "2 manuscript" in check.detail
    assert lost not in check.detail and "905" not in check.detail
