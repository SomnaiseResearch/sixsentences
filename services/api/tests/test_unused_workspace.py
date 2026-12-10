"""An extension erases a workspace nobody ever used, journaled under its own reason."""

from __future__ import annotations

import subprocess
import sys
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from extension_site import HOOK_VARIANTS, SAMPLE, ExtensionSite
from sqlalchemy import func, insert, select

from sixsentences_server import extensions
from sixsentences_server.config import Settings
from sixsentences_server.core.auth import create_api_key, provision_owner
from sixsentences_server.core.db import AuthToken, Org, User, db_session, init_db
from sixsentences_server.extension_api import purge_unused_workspace
from sixsentences_server.extensions import ExtensionError
from sixsentences_server.ops.erasure import (
    cleanup_replayed_erasure_artifacts,
    replay_erasure_events,
)
from sixsentences_server.ops.erasure_ledger import ErasureLedgerError, read_events

PASSWORD = "StrongPass123!"
REASON = "sample_unused_workspace"
SERVICE = Path(__file__).resolve().parents[1]


@pytest.fixture
def sample(settings: Settings, extension_site: ExtensionSite) -> Iterator[ExtensionSite]:
    """The sample extension enabled, with its tables."""
    del settings
    extension_site.install("sample-extension", SAMPLE)
    extension_site.install("hook-variants", HOOK_VARIANTS)
    extension_site.enable("sample")
    extensions.loaded()
    init_db()
    yield extension_site


def _invited(email: str = "guest@example.org") -> tuple[int, int]:
    """An owner created for someone else, who has not signed in; with a note of the sample."""
    from sample_extension.models import notes

    with db_session() as session:
        owner = provision_owner(session, email, PASSWORD, f"Lab of {email}")
        session.execute(insert(notes).values(org_id=owner.org_id, body="welcome"))
        return owner.id, owner.org_id


def _counts(org_id: int) -> tuple[int, int, int]:
    from sample_extension.models import notes

    with db_session() as session:
        return (
            int(session.scalar(select(func.count()).where(Org.id == org_id)) or 0),
            int(session.scalar(select(func.count()).where(User.org_id == org_id)) or 0),
            int(session.scalar(select(func.count()).where(notes.c.org_id == org_id)) or 0),
        )


def test_an_unused_workspace_is_erased_and_journaled_with_the_extension_reason(
    sample: ExtensionSite, settings: Settings
) -> None:
    user_id, org_id = _invited()
    kept_user, kept_org = _invited("other@example.org")

    erased = purge_unused_workspace(org_id, reason=REASON)

    events = read_events(settings)
    assert erased is True
    assert _counts(org_id) == (0, 0, 0)
    assert _counts(kept_org) == (1, 1, 1)
    assert [(e.subject, e.reason, e.org_id, e.user_id) for e in events] == [
        ("workspace", REASON, org_id, user_id)
    ]
    assert kept_user != user_id


def test_a_workspace_without_accounts_is_journaled_as_an_orphan(
    sample: ExtensionSite, settings: Settings
) -> None:
    with db_session() as session:
        org = Org(name="Empty")
        session.add(org)
        session.flush()
        org_id = org.id

    assert purge_unused_workspace(org_id, reason=REASON) is True

    events = read_events(settings)
    assert [(e.subject, e.reason, e.org_id, e.user_id) for e in events] == [
        ("orphan_workspace", REASON, org_id, None)
    ]
    assert _counts(org_id) == (0, 0, 0)


@pytest.mark.parametrize("use", ["signed in", "session", "revoked session", "api key"])
def test_a_used_workspace_is_left_alone(
    sample: ExtensionSite, settings: Settings, use: str
) -> None:
    user_id, org_id = _invited()
    with db_session() as session:
        user = session.get(User, user_id)
        assert user is not None
        if use == "signed in":
            user.first_login_at = datetime.now(UTC)
        elif use == "api key":
            create_api_key(session, user, "script", scopes=("research:read",))
        else:
            session.add(
                AuthToken(
                    org_id=org_id,
                    user_id=user_id,
                    kind="session",
                    token_hash="0" * 64,
                    prefix="six_",
                    revoked_at=datetime.now(UTC) if use == "revoked session" else None,
                )
            )

    assert purge_unused_workspace(org_id, reason=REASON) is False

    assert _counts(org_id) == (1, 1, 1)
    assert read_events(settings) == []


def test_an_account_older_than_the_token_retention_counts_as_used(
    sample: ExtensionSite, settings: Settings
) -> None:
    from sixsentences_server.core.auth import register

    days = settings.auth_token_retention_days
    old_id, old_org = _invited("old@example.org")
    recent_id, recent_org = _invited("recent@example.org")
    with db_session() as session:
        user, _token = register(session, "signed-up@example.org", PASSWORD, "Signed up")
        signed_up, signed_up_org = user.id, user.org_id
    with db_session() as session:
        for user_id, age in ((old_id, days + 1), (recent_id, days - 1), (signed_up, days + 1)):
            account = session.get(User, user_id)
            assert account is not None
            account.created_at = datetime.now(UTC) - timedelta(days=age)
        session.query(AuthToken).filter(AuthToken.user_id == signed_up).delete()

    assert purge_unused_workspace(old_org, reason=REASON) is False
    assert purge_unused_workspace(signed_up_org, reason=REASON) is False
    assert purge_unused_workspace(recent_org, reason=REASON) is True

    assert _counts(old_org) == (1, 1, 1)
    assert _counts(recent_org) == (0, 0, 0)
    with db_session() as session:
        assert session.get(Org, signed_up_org) is not None


def test_a_missing_workspace_changes_nothing(sample: ExtensionSite, settings: Settings) -> None:
    assert purge_unused_workspace(4242, reason=REASON) is False
    assert read_events(settings) == []


@pytest.mark.parametrize("reason", ["account_request", "admin_request", "made_up"])
def test_a_reason_no_enabled_extension_declares_is_refused_first(
    sample: ExtensionSite, settings: Settings, reason: str
) -> None:
    _, org_id = _invited()

    with pytest.raises(ErasureLedgerError, match=f"the erasure reason '{reason}' is not one"):
        purge_unused_workspace(org_id, reason=reason)

    assert _counts(org_id) == (1, 1, 1)
    assert read_events(settings) == []


def test_without_the_extension_its_reason_is_refused(
    settings: Settings, extension_site: ExtensionSite
) -> None:
    extension_site.enable()
    init_db()
    with db_session() as session:
        org_id = provision_owner(session, "guest@example.org", PASSWORD, "Lab").org_id

    with pytest.raises(ErasureLedgerError):
        purge_unused_workspace(org_id, reason=REASON)

    with db_session() as session:
        assert session.get(Org, org_id) is not None
    assert read_events(settings) == []


def test_a_failing_participant_rolls_the_erasure_back_without_a_journal_entry(
    settings: Settings, extension_site: ExtensionSite
) -> None:
    extension_site.install("sample-extension", SAMPLE)
    extension_site.install("hook-variants", HOOK_VARIANTS)
    extension_site.enable("sample", "failing_participant")
    extensions.loaded()
    init_db()
    _, org_id = _invited()

    with pytest.raises(ExtensionError, match="'failing_participant' could not erase its rows"):
        purge_unused_workspace(org_id, reason=REASON)

    assert _counts(org_id) == (1, 1, 1)
    assert read_events(settings) == []


def test_a_restore_erases_the_workspace_again(sample: ExtensionSite, settings: Settings) -> None:
    user_id, org_id = _invited()
    with db_session() as session:
        org = session.get(Org, org_id)
        user = session.get(User, user_id)
        assert org is not None and user is not None
        restored_org = {"id": org.id, "name": org.name}
        restored_user = {
            column.name: getattr(user, column.name) for column in User.__table__.columns
        }
    assert purge_unused_workspace(org_id, reason=REASON) is True
    with db_session() as session:
        session.execute(insert(Org).values(**restored_org))
        session.execute(insert(User).values(**restored_user))

    with db_session() as session:
        report = replay_erasure_events(session, settings=settings)
    cleanup_replayed_erasure_artifacts(report, settings)

    assert report["applied"]["workspace"] == 1
    assert _counts(org_id)[:2] == (0, 0)


def test_the_sample_command_purges_an_unused_workspace(
    sample: ExtensionSite, settings: Settings
) -> None:
    _, org_id = _invited()
    environment = sample.environment(
        "sample",
        SIX_DATABASE_URL=settings.resolved_database_url,
        SIX_DATA_DIR=str(settings.data_dir),
        SIX_ERASURE_LEDGER_PATH=str(settings.resolved_erasure_ledger_path),
    )
    command: list[Any] = [
        sys.executable,
        "-c",
        "import sys; from sixsentences_server.cli import app; sys.exit(app())",
        "sample",
        "purge-unused",
        "--org-id",
        str(org_id),
    ]

    first = subprocess.run(command, cwd=SERVICE, env=environment, capture_output=True, text=True)
    again = subprocess.run(command, cwd=SERVICE, env=environment, capture_output=True, text=True)

    assert (first.returncode, first.stdout) == (0, "erased\n"), first.stderr
    assert (again.returncode, again.stdout) == (
        0,
        "nothing erased: the workspace is gone or was used\n",
    ), again.stderr
    assert [event.reason for event in read_events(settings)] == [REASON]
