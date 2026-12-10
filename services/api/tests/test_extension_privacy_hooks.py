"""Account-data hooks of the sample extension: deletion, erasure, export and the journal."""

from __future__ import annotations

import io
import json
import logging
import zipfile
from collections.abc import Iterator
from typing import Any

import pytest
from extension_site import HOOK_VARIANTS, SAMPLE, ExtensionSite
from fastapi.testclient import TestClient
from sqlalchemy import delete, insert, select
from typer.testing import CliRunner

from sixsentences_server import extensions
from sixsentences_server.api.app import create_app
from sixsentences_server.api.startup import warn_about_configuration
from sixsentences_server.config import Settings
from sixsentences_server.core.auth import add_member, provision_owner
from sixsentences_server.core.db import Org, User, db_session, init_db
from sixsentences_server.extensions import ErasureBlocker, ExtensionError
from sixsentences_server.ops.erasure import (
    cleanup_replayed_erasure_artifacts,
    replay_erasure_events,
    verify_erasure_events,
)
from sixsentences_server.ops.erasure_ledger import ErasureLedgerError, append_event, read_events
from sixsentences_server.ops.orphan_workspace_cleanup import purge_orphan_workspaces

PASSWORD = "StrongPass123!"
UNKNOWN_SUBJECT = (
    "the erasure journal records the subject 'sample_contact', which no enabled extension "
    "declares; nothing was replayed"
)


@pytest.fixture
def site(settings: Settings, extension_site: ExtensionSite) -> Iterator[ExtensionSite]:
    """The sample extension and the hook variants, installed but not yet enabled."""
    del settings
    extension_site.install("sample-extension", SAMPLE)
    extension_site.install("hook-variants", HOOK_VARIANTS)
    yield extension_site


def _tables() -> Any:
    from sample_extension.models import contacts, notes

    return contacts, notes


def _schema() -> None:
    """Load the enabled extensions, then create the community and extension tables."""
    extensions.loaded()
    init_db()


def _owner(client: TestClient, email: str = "ada@example.org") -> tuple[int, int]:
    """Register an owner and sign the client in as that owner."""
    created = client.post(
        "/auth/register",
        json={"email": email, "password": PASSWORD, "name": "Ada", "org_name": email},
    )
    assert created.status_code == 201, created.text
    client.headers["Authorization"] = f"Bearer {created.json()['token']}"
    return created.json()["user"]["id"], created.json()["org_id"]


def _member(org_id: int, email: str = "lin@example.org") -> tuple[TestClient, int]:
    """Add a member to ``org_id`` and return a client signed in as that member."""
    with db_session() as session:
        member_id = add_member(session, org_id, email, PASSWORD, "member", "Lin").id
    client = TestClient(create_app())
    signed_in = client.post("/auth/login", json={"email": email, "password": PASSWORD})
    client.headers["Authorization"] = f"Bearer {signed_in.json()['token']}"
    return client, member_id


def _rows(table: Any) -> list[dict[str, Any]]:
    with db_session() as session:
        return [dict(row) for row in session.execute(select(table).order_by(table.c.id)).mappings()]


def _delete(client: TestClient) -> Any:
    return client.request("DELETE", "/auth/account", json={"password": PASSWORD})


def test_a_blocker_refuses_a_deletion_before_anything_is_journaled(
    site: ExtensionSite, settings: Settings
) -> None:
    site.enable("sample")
    client = TestClient(create_app())
    _, org_id = _owner(client)
    member, _ = _member(org_id)
    assert client.post("/sample/notes", json={"body": "hold: open contract"}).status_code == 201

    wrong_password = client.request("DELETE", "/auth/account", json={"password": "wrong"})
    blocked = _delete(client)
    journal_after_block = read_events(settings)
    member_deleted = _delete(member)
    contacts, notes = _tables()
    with db_session() as session:
        session.execute(delete(notes))
    owner_deleted = _delete(client)

    assert (wrong_password.status_code, blocked.status_code) == (403, 409)
    assert blocked.json() == {"detail": {"code": "sample_note_on_hold"}}
    assert journal_after_block == []
    assert member_deleted.json() == {"deleted": "account"}
    assert owner_deleted.json() == {"deleted": "workspace", "storage_cleanup": "complete"}
    assert [event.subject for event in read_events(settings)] == ["member", "workspace"]


@pytest.mark.parametrize("variant", ["failing_blocker", "vague_blocker"])
def test_a_check_that_fails_blocks_the_deletion_as_unavailable(
    site: ExtensionSite, settings: Settings, variant: str
) -> None:
    site.enable(variant)
    client = TestClient(create_app())
    _, org_id = _owner(client)

    refused = _delete(client)

    assert (refused.status_code, refused.json()) == (
        503,
        {"detail": {"code": "erasure_check_unavailable"}},
    )
    assert read_events(settings) == []
    with db_session() as session:
        assert session.get(Org, org_id) is not None


def test_erasure_blockers_answer_only_409_or_503_with_a_code() -> None:
    assert ErasureBlocker(409, "sample_note_on_hold").status == 409
    with pytest.raises(ValueError, match="answers 409 or 503"):
        ErasureBlocker(403, "forbidden")
    with pytest.raises(ValueError, match="lower-case word"):
        ErasureBlocker(503, "Not available")


def test_participants_erase_extension_rows_before_the_community_rows(
    site: ExtensionSite, enforced_foreign_keys: None
) -> None:
    del enforced_foreign_keys
    site.enable("sample")
    client = TestClient(create_app())
    owner_id, org_id = _owner(client)
    member, member_id = _member(org_id)
    other = TestClient(create_app())
    other_id, other_org_id = _owner(other, "grace@example.org")
    for signed_in in (client, member, other):
        assert signed_in.post("/sample/contacts").status_code == 201
    assert client.post("/sample/notes", json={"body": "first"}).status_code == 201
    assert other.post("/sample/notes", json={"body": "elsewhere"}).status_code == 201
    contacts, notes = _tables()

    assert _delete(member).json() == {"deleted": "account"}
    after_member = [row["user_id"] for row in _rows(contacts)]
    assert _delete(client).json()["deleted"] == "workspace"

    assert after_member == [owner_id, other_id]
    assert [row["user_id"] for row in _rows(contacts)] == [other_id]
    assert [(row["org_id"], row["body"]) for row in _rows(notes)] == [(other_org_id, "elsewhere")]
    with db_session() as session:
        assert session.get(User, member_id) is None
        assert session.get(Org, org_id) is None


def test_a_participant_that_fails_rolls_back_before_anything_is_journaled(
    site: ExtensionSite, settings: Settings
) -> None:
    site.enable("failing_participant")
    client = TestClient(create_app())
    owner_id, org_id = _owner(client)
    member, member_id = _member(org_id)

    with pytest.raises(ExtensionError, match="'failing_participant' could not erase its rows"):
        _delete(member)
    with pytest.raises(ExtensionError, match=f"rows of workspace {org_id}"):
        _delete(client)

    assert read_events(settings) == []
    with db_session() as session:
        assert session.get(Org, org_id) is not None
        assert session.get(User, owner_id) is not None
        assert session.get(User, member_id) is not None


def test_a_participant_that_returns_a_value_fails_the_erasure(
    site: ExtensionSite, settings: Settings
) -> None:
    site.enable("returning_participant")
    client = TestClient(create_app())
    owner_id, org_id = _owner(client)

    with pytest.raises(ExtensionError, match="'returning_participant' returned bool from"):
        _delete(client)

    assert read_events(settings) == []
    with db_session() as session:
        assert session.get(User, owner_id) is not None


def test_participants_of_an_orphan_cleanup_run_before_its_journal_entry(
    site: ExtensionSite, settings: Settings
) -> None:
    site.enable("failing_participant")
    _schema()
    with db_session() as session:
        orphan = Org(name="Orphan Lab")
        session.add(orphan)
        session.flush()
        orphan_id = orphan.id

    with (
        pytest.raises(ExtensionError, match=f"rows of workspace {orphan_id}"),
        db_session() as (session),
    ):
        purge_orphan_workspaces(session, settings=settings, org_ids=[orphan_id])

    assert read_events(settings) == []
    with db_session() as session:
        assert session.get(Org, orphan_id) is not None


def test_a_journal_failure_rolls_the_participants_back(
    site: ExtensionSite, settings: Settings
) -> None:
    site.enable("sample")
    client = TestClient(create_app())
    _, org_id = _owner(client)
    assert client.post("/sample/notes", json={"body": "kept"}).status_code == 201
    settings.erasure_ledger_hmac_key = "too-short"

    refused = _delete(client)

    _, notes = _tables()
    assert (refused.status_code, refused.json()) == (
        503,
        {"detail": "Account deletion is temporarily unavailable. No data was removed."},
    )
    assert [row["body"] for row in _rows(notes)] == ["kept"]
    with db_session() as session:
        assert session.get(Org, org_id) is not None


def test_a_participant_that_fails_during_replay_rolls_the_replay_back(
    site: ExtensionSite, settings: Settings
) -> None:
    site.enable("failing_participant")
    _schema()
    with db_session() as session:
        owner = provision_owner(session, "restored@example.org", PASSWORD, "Restored Lab")
        org_id, owner_id = owner.org_id, owner.id
    append_event(
        settings,
        subject="workspace",
        reason="account_request",
        email="restored@example.org",
        org_id=org_id,
        user_id=owner_id,
    )

    with (
        pytest.raises(ExtensionError, match="'failing_participant' could not erase"),
        db_session() as (session),
    ):
        replay_erasure_events(session, settings=settings)

    with db_session() as session:
        assert session.get(Org, org_id) is not None


def test_replay_lets_participants_erase_restored_extension_rows(
    site: ExtensionSite, settings: Settings
) -> None:
    site.enable("sample")
    _schema()
    contacts, notes = _tables()
    with db_session() as session:
        owner = provision_owner(session, "restored@example.org", PASSWORD, "Restored Lab")
        session.execute(insert(notes).values(org_id=owner.org_id, body="restored"))
        session.execute(insert(contacts).values(email=owner.email, user_id=owner.id))
        org_id, owner_id = owner.org_id, owner.id
    append_event(
        settings,
        subject="workspace",
        reason="account_request",
        email="restored@example.org",
        org_id=org_id,
        user_id=owner_id,
    )

    with db_session() as session:
        report = replay_erasure_events(session, settings=settings)
    cleanup_replayed_erasure_artifacts(report, settings)

    assert report["applied"]["workspace"] == 1
    assert (_rows(notes), _rows(contacts)) == ([], [])


def test_the_export_carries_extension_tables_for_owners_and_members(site: ExtensionSite) -> None:
    site.enable("sample")
    client = TestClient(create_app())
    owner_id, org_id = _owner(client)
    member, member_id = _member(org_id)
    for signed_in in (client, member):
        assert signed_in.post("/sample/contacts").status_code == 201
    assert client.post("/sample/notes", json={"body": "first"}).status_code == 201

    owner_archive = _export(client)
    member_archive = _export(member)

    owner_tables = owner_archive["manifest"]["inventory"]["tables"]
    assert (owner_tables["sample_notes"], owner_tables["sample_contacts"]) == (1, 1)
    assert owner_archive["data/sample_notes.json"] == [{"id": 1, "org_id": org_id, "body": "first"}]
    assert owner_archive["data/sample_contacts.json"] == [
        {"id": 1, "email": "ada@example.org", "user_id": owner_id}
    ]
    fields = {
        field["name"]: field["type"]
        for field in owner_archive["schema"]["tables"]["sample_notes"]["fields"]
    }
    assert fields == {"id": "INTEGER", "org_id": "INTEGER", "body": "VARCHAR(200)"}
    member_tables = member_archive["manifest"]["inventory"]["tables"]
    assert "sample_notes" not in member_tables
    assert member_archive["data/sample_contacts.json"] == [
        {"id": 2, "email": "lin@example.org", "user_id": member_id}
    ]


def test_extension_rows_follow_the_secret_free_export_rules(site: ExtensionSite) -> None:
    site.enable("secretive_export")
    client = TestClient(create_app())
    _owner(client)

    archive = _export(client)

    assert archive["data/keyed_rows.json"] == [
        {
            "label": "kept",
            "settings": {"colour": "kept"},
            "created_at": "2026-12-06T12:00:00+00:00",
        }
    ]
    assert archive["manifest"]["inventory"]["tables"]["keyed_rows"] == 1
    assert "empty_rows" not in archive["manifest"]["inventory"]["tables"]
    assert "data/empty_rows.json" not in archive


@pytest.mark.parametrize(
    ("enabled", "message"),
    [
        (
            ("colliding_export",),
            "'colliding_export' exports the table 'projects', which the community already exports",
        ),
        (
            ("sample", "echo_export"),
            "'echo_export' exports the table 'sample_notes', which extension 'sample' already "
            "exports",
        ),
        (("unsafe_export_name",), "'unsafe_export_name' exports a table named '../escape'"),
        (("failing_export",), "'failing_export' could not export its tables: the hook is broken"),
        (
            ("broken_rows_export",),
            "'broken_rows_export' could not export the rows of table 'broken_rows': the rows ran "
            "out",
        ),
        (("opaque_export",), "'opaque_export' exports a value in table 'opaque_rows' that is not"),
    ],
)
def test_an_export_that_would_be_incomplete_fails_instead(
    site: ExtensionSite, enabled: tuple[str, ...], message: str
) -> None:
    site.enable(*enabled)
    client = TestClient(create_app())
    _owner(client)

    with pytest.raises(ExtensionError, match=message):
        client.post("/auth/account/export", json={"password": PASSWORD})


def test_extension_subjects_join_the_signed_chain(site: ExtensionSite, settings: Settings) -> None:
    site.enable("sample")
    _schema()
    from sample_extension.privacy import erase_contact

    contacts, _ = _tables()
    with db_session() as session:
        session.execute(insert(contacts).values(email="reader@example.org"))
    append_event(
        settings,
        subject="orphan_workspace",
        reason="admin_request",
        email="orphan-workspace:7",
        org_id=7,
    )
    with db_session() as session:
        erased = erase_contact(session, settings, " Reader@Example.org ")
        missing = erase_contact(session, settings, "nobody@example.org")
    append_event(
        settings,
        subject="orphan_workspace",
        reason="admin_request",
        email="orphan-workspace:8",
        org_id=8,
    )

    events = read_events(settings)
    assert (erased, missing) == (True, False)
    assert [(event.subject, event.reason) for event in events] == [
        ("orphan_workspace", "admin_request"),
        ("sample_contact", "sample_contact_request"),
        ("orphan_workspace", "admin_request"),
    ]
    assert (events[1].org_id, events[1].user_id) == (None, None)
    assert [event.previous_signature for event in events[1:]] == [
        event.signature for event in events[:-1]
    ]
    assert verify_erasure_events(settings)["verified_events"] == 3
    assert "reader@example.org" not in settings.resolved_erasure_ledger_path.read_text()
    assert _rows(contacts) == []


def test_without_the_extension_its_journal_records_stay_readable_and_stop_only_replay(
    site: ExtensionSite, settings: Settings
) -> None:
    site.enable("sample")
    _schema()
    contacts, _ = _tables()
    with db_session() as session:
        owner = provision_owner(session, "kept@example.org", PASSWORD, "Kept Lab")
        session.execute(insert(contacts).values(email="reader@example.org"))
    append_event(
        settings,
        subject="sample_contact",
        reason="sample_contact_request",
        email="reader@example.org",
    )

    site.enable()
    with pytest.raises(ErasureLedgerError, match="unsupported erasure subject: sample_contact"):
        append_event(
            settings,
            subject="sample_contact",
            reason="account_request",
            email="reader@example.org",
        )
    with pytest.raises(ErasureLedgerError, match="unsupported erasure reason: sample_contact_req"):
        append_event(
            settings,
            subject="workspace",
            reason="sample_contact_request",
            email="kept@example.org",
            org_id=owner.org_id,
            user_id=owner.id,
        )
    appended = append_event(
        settings,
        subject="workspace",
        reason="account_request",
        email="kept@example.org",
        org_id=owner.org_id,
        user_id=owner.id,
    )
    events = read_events(settings)
    verified = verify_erasure_events(settings)
    with pytest.raises(ErasureLedgerError, match=UNKNOWN_SUBJECT), db_session() as session:
        replay_erasure_events(session, settings=settings)

    assert [(event.subject, event.reason) for event in events] == [
        ("sample_contact", "sample_contact_request"),
        ("workspace", "account_request"),
    ]
    assert events[1].previous_signature == events[0].signature
    assert events[1] == appended
    assert (verified["verified_events"], verified["passed"]) == (2, True)
    assert [row["email"] for row in _rows(contacts)] == ["reader@example.org"]
    with db_session() as session:
        assert session.get(Org, owner.org_id) is not None

    site.enable("sample")
    with db_session() as session:
        report = replay_erasure_events(session, settings=settings)
    cleanup_replayed_erasure_artifacts(report, settings)
    assert (report["applied"]["sample_contact"], report["applied"]["workspace"]) == (1, 1)


def test_startup_warns_about_journal_records_no_enabled_extension_declares(
    site: ExtensionSite, settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    site.enable("sample")
    _schema()
    append_event(
        settings,
        subject="sample_contact",
        reason="sample_contact_request",
        email="reader@example.org",
    )
    with caplog.at_level(logging.WARNING, logger="sixsentences_server.api.startup"):
        warn_about_configuration(settings)
    assert not caplog.records

    site.enable()
    with caplog.at_level(logging.WARNING, logger="sixsentences_server.api.startup"):
        warn_about_configuration(settings)

    assert [record.levelname for record in caplog.records] == ["WARNING"]
    message = caplog.records[0].getMessage()
    assert "'sample_contact'" in message and "'sample_contact_request'" in message
    assert "SIX_EXTENSIONS" in message


def test_replay_erases_a_restored_contact_entry_again(
    site: ExtensionSite, settings: Settings
) -> None:
    site.enable("sample")
    _schema()
    from sample_extension.privacy import erase_contact

    contacts, _ = _tables()
    with db_session() as session:
        session.execute(insert(contacts).values(email="reader@example.org"))
        session.execute(insert(contacts).values(email="stays@example.org"))
    with db_session() as session:
        assert erase_contact(session, settings, "reader@example.org")
    with db_session() as session:
        session.execute(insert(contacts).values(email="reader@example.org"))

    with db_session() as session:
        first = replay_erasure_events(session, settings=settings)
    cleanup_replayed_erasure_artifacts(first, settings)
    with db_session() as session:
        again = replay_erasure_events(session, settings=settings)
    cleanup_replayed_erasure_artifacts(again, settings)

    assert list(first["applied"].items()) == [
        ("workspace", 0),
        ("orphan_workspace", 0),
        ("member", 0),
        ("sample_contact", 1),
    ]
    assert again["applied"]["sample_contact"] == 0
    assert again["already_absent"]["sample_contact"] == 1
    assert [row["email"] for row in _rows(contacts)] == ["stays@example.org"]


@pytest.mark.parametrize(
    ("variant", "subject", "message"),
    [
        (
            "failing_replay",
            "fragile_entry",
            "could not replay erasure event .* \\(fragile_entry\\)",
        ),
        ("vague_replay", "vague_entry", "answered 'done' for erasure event"),
    ],
)
def test_a_replay_that_fails_stops_and_rolls_back(
    site: ExtensionSite, settings: Settings, variant: str, subject: str, message: str
) -> None:
    site.enable(variant)
    _schema()
    with db_session() as session:
        owner = provision_owner(session, "erased@example.org", PASSWORD, "Erased Lab")
        org_id, owner_id = owner.org_id, owner.id
    append_event(
        settings,
        subject="workspace",
        reason="account_request",
        email="erased@example.org",
        org_id=org_id,
        user_id=owner_id,
    )
    append_event(
        settings,
        subject=subject,
        reason=f"{subject.split('_')[0]}_request",
        email="entry@example.org",
    )

    with pytest.raises(ExtensionError, match=f"'{variant}' {message}"), db_session() as session:
        replay_erasure_events(session, settings=settings)

    with db_session() as session:
        assert session.get(Org, org_id) is not None


def test_the_erase_contact_command_journals_before_it_deletes(
    site: ExtensionSite, settings: Settings
) -> None:
    site.enable("sample")
    _schema()
    from sample_extension.commands import sample

    contacts, _ = _tables()
    with db_session() as session:
        session.execute(insert(contacts).values(email="reader@example.org"))

    erased = CliRunner().invoke(sample, ["erase-contact", "--email", "reader@example.org"])
    missing = CliRunner().invoke(sample, ["erase-contact", "--email", "reader@example.org"])

    assert (erased.exit_code, erased.output) == (0, "erased\n")
    assert (missing.exit_code, missing.output) == (0, "no such contact\n")
    assert [event.subject for event in read_events(settings)] == ["sample_contact"]


def _export(client: TestClient) -> dict[str, Any]:
    """Every JSON member of an account export, with the manifest and schema under short names."""
    exported = client.post("/auth/account/export", json={"password": PASSWORD})
    assert exported.status_code == 200, exported.text
    archive = zipfile.ZipFile(io.BytesIO(exported.content))
    members: dict[str, Any] = {
        name: json.loads(archive.read(name))
        for name in archive.namelist()
        if name.endswith(".json")
    }
    members["manifest"] = members.pop("manifest.json")
    members["schema"] = members.pop("schema.json")
    return members
