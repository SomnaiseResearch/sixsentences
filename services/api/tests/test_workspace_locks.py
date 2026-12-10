"""Workspace accounting locks, the foreign key checks of other sessions, lock waits."""

from collections.abc import Callable

import pytest
from sqlalchemy import select, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

import sixsentences_server.core.db as dbmod
from sixsentences_server.config import Settings, get_settings
from sixsentences_server.core.db import Org, db_session, get_default_org, get_engine, init_db
from sixsentences_server.core.entitlements import (
    begin_ai_action,
    check_can_add_member,
    check_storage_available,
)


def _storage(session: Session, org: Org) -> None:
    check_storage_available(session, org, 1)


def _ai_action(session: Session, org: Org) -> None:
    begin_ai_action(session, org, action="interview_chat", resource_type="interview", resource_id=1)


def _member(session: Session, org: Org) -> None:
    check_can_add_member(session, org)


@pytest.mark.parametrize(
    "lock_workspace", [_storage, _ai_action, _member], ids=["storage", "ai_action", "member"]
)
def test_workspace_accounting_lock_leaves_foreign_key_checks_free(
    settings: Settings, lock_workspace: Callable[[Session, Org], None]
) -> None:
    """Accounting serializes on the workspace row with FOR NO KEY UPDATE.

    A row that another session inserts for the workspace, such as the usage of a
    model call, takes FOR KEY SHARE on the workspace row for its foreign key
    check. Under FOR UPDATE that insert waited until the accounting transaction
    ended, which for a chat turn was the turn itself.
    """
    init_db()
    engine = get_engine()
    if engine.dialect.name != "postgresql":
        pytest.skip("row lock strengths exist only on PostgreSQL")
    with db_session() as session:
        org = get_default_org(session)
        session.commit()
        lock_workspace(session, org)
        with engine.connect() as other:
            checked = other.scalar(
                select(Org.id)
                .where(Org.id == org.id)
                .with_for_update(read=True, key_share=True, nowait=True)
            )
        assert checked == org.id


def _engine_with_lock_timeout(monkeypatch: pytest.MonkeyPatch, seconds: str) -> Engine:
    """Rebuild the engine of this test with ``SIX_DATABASE_LOCK_TIMEOUT_SECONDS``."""
    monkeypatch.setenv("SIX_DATABASE_LOCK_TIMEOUT_SECONDS", seconds)
    get_settings.cache_clear()
    if dbmod._engine is not None:
        dbmod._engine.dispose()
    dbmod._engine = None
    dbmod._session_factory = None
    return get_engine()


def test_the_lock_timeout_defaults_to_two_minutes_and_zero_removes_it(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert Settings().database_lock_timeout_seconds == 120
    if get_engine().dialect.name != "postgresql":
        pytest.skip("SQLite bounds lock waits with its busy timeout")
    with get_engine().connect() as connection:
        assert connection.scalar(text("SHOW lock_timeout")) == "2min"
    with _engine_with_lock_timeout(monkeypatch, "0").connect() as connection:
        assert connection.scalar(text("SHOW lock_timeout")) == "0"


def test_a_lock_wait_fails_after_the_configured_timeout(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A request that waits for a row its other session holds fails instead of hanging."""
    engine = _engine_with_lock_timeout(monkeypatch, "0.5")
    if engine.dialect.name != "postgresql":
        pytest.skip("SQLite bounds lock waits with its busy timeout")
    init_db()
    with db_session() as session:
        org_id = get_default_org(session).id
        assert session.scalar(text("SHOW lock_timeout")) == "500ms"
    with engine.connect() as holder:
        holder.execute(select(Org.id).where(Org.id == org_id).with_for_update())
        with pytest.raises(OperationalError, match="lock timeout"), db_session() as session:
            session.execute(select(Org.id).where(Org.id == org_id).with_for_update())
