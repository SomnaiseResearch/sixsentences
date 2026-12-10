"""Erase a workspace that nobody ever used, as an account deletion erases one.

An extension that creates workspaces for other people, for example through an
invitation, can take one back while it is still unused: the erasure runs the
community purge, journals it under a reason the extension declares, and is
replayed after a restore like every other workspace erasure.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from sixsentences_server import extension_hooks, extensions
from sixsentences_server.config import Settings, get_settings
from sixsentences_server.core.db import AuthToken, Org, User, db_session
from sixsentences_server.ops.erasure_ledger import ErasureLedgerError, append_event

_SIGN_IN_TOKENS = ("session", "api_key")


def purge_unused_workspace(org_id: int, *, reason: str) -> bool:
    """Erase the workspace ``org_id`` if none of its accounts was ever used; True if erased.

    ``reason`` is the erasure journal reason, one that an enabled extension
    declares in ``erasure_reasons``; another one raises ``ErasureLedgerError``
    before anything changes. An account counts as used once it has signed in
    (``first_login_at`` is set), while it holds a session or an API key, even a
    revoked or expired one, and once it is older than
    ``SIX_AUTH_TOKEN_RETENTION_DAYS``, after which retention may have removed
    the record of a session. False means nothing changed: the workspace does not
    exist or one of its accounts was used.

    The erasure runs in a transaction of its own, as an account deletion does:
    enabled extensions erase their rows, the journal entry is written, then the
    workspace and every account in it are deleted. A workspace without accounts
    is journaled as an orphan workspace. Its files are removed after the commit;
    an ``OSError`` from that step means the database erasure is complete and
    files are left for the operator.
    """
    from sixsentences_server.api.platform.privacy import (  # noqa: PLC0415
        _cleanup_workspace_erasure_artifacts,
        _purge_workspace_database,
    )

    if reason not in extensions.erasure_reasons():
        raise ErasureLedgerError(
            f"the erasure reason {reason!r} is not one that an enabled extension declares"
        )
    settings = get_settings()
    with db_session() as session:
        if session.get_bind().dialect.name == "sqlite":
            session.connection().exec_driver_sql("BEGIN IMMEDIATE")
        org = session.scalar(select(Org).where(Org.id == org_id).with_for_update())
        if org is None or _was_used(session, org_id, settings):
            return False
        anchor = session.scalar(
            select(User)
            .where(User.org_id == org_id)
            .order_by((User.role == "owner").desc(), User.id)
        )
        extension_hooks.before_erasure(session, "workspace", org_id)
        if anchor is None:
            append_event(
                settings,
                subject="orphan_workspace",
                reason=reason,
                email=f"orphan-workspace:{org_id}",
                org_id=org_id,
            )
        else:
            append_event(
                settings,
                subject="workspace",
                reason=reason,
                email=anchor.email,
                org_id=org_id,
                user_id=anchor.id,
            )
        artifacts = _purge_workspace_database(session, org_id)
    try:
        _cleanup_workspace_erasure_artifacts(artifacts, settings)
    except OSError:
        logging.getLogger(__name__).exception(
            "workspace %s database erasure completed but file cleanup failed", org_id
        )
        raise
    return True


def _was_used(session: Session, org_id: int, settings: Settings) -> bool:
    """Whether an account of the workspace may have signed in.

    A session or an API key leaves a token row that retention removes no sooner
    than ``SIX_AUTH_TOKEN_RETENTION_DAYS`` after it was issued. For an older
    account the lack of one proves nothing, so that account counts as used.
    """
    kept_since = datetime.now(UTC) - timedelta(days=max(1, settings.auth_token_retention_days))
    accounts = select(User.id).where(User.org_id == org_id)
    signed_in = session.scalar(
        select(User.id)
        .where(
            User.org_id == org_id,
            or_(User.first_login_at.is_not(None), User.created_at <= kept_since),
        )
        .limit(1)
    )
    token = session.scalar(
        select(AuthToken.id)
        .where(AuthToken.user_id.in_(accounts), AuthToken.kind.in_(_SIGN_IN_TOKENS))
        .limit(1)
    )
    return signed_in is not None or token is not None
