"""Run the hooks of enabled extensions that need a session, with their failure rules.

Hooks run in the order of ``SIX_EXTENSIONS``. Gates fail closed: a signup check
or gate that raises or answers something other than the documented values
refuses the signup, and an erasure blocker that raises blocks the deletion; the
log names the extension and the exception type, never the attempt or the
exception text. Hooks that add or remove data never lose it quietly: account
fields, export tables, erasure participants, journal replays and the hooks that
add rows for a new or confirmed account or to a workspace list that raise,
collide or answer the wrong shape stop the request or the command with an
``ExtensionError`` that names the extension, and the transaction they ran in is
rolled back. Model access fails closed too: a decision that fails keeps the
locked models locked. A mail layout that fails falls back to the community
layout, so the mail still goes out. Without enabled extensions every function
here returns the community decision without opening a session.
"""

from __future__ import annotations

import inspect
import json
import logging
import re
from collections.abc import Callable, Mapping
from functools import partial
from typing import TYPE_CHECKING, Any, Literal

from sqlalchemy.orm import Session

from sixsentences_server import extensions
from sixsentences_server.config import Settings, get_settings
from sixsentences_server.core.db import Org, User, db_session
from sixsentences_server.extensions import (
    AccountOrigin,
    ErasureBlocker,
    ExtensionError,
    ListedCollection,
    ModelAccess,
    SignupAttempt,
    SignupDecision,
)
from sixsentences_server.ops.erasure_ledger import ErasureEvent

if TYPE_CHECKING:
    from sixsentences_server.core.auth import AuthContext
    from sixsentences_server.mail.templates import MailLayout

logger = logging.getLogger(__name__)

CHECK_UNAVAILABLE = ErasureBlocker(503, "erasure_check_unavailable")
_MAIL_PARTS = ("title", "intro", "action_label", "action_url")
COMMUNITY_MODEL_ACCESS = ModelAccess(unlocked=True, scope="community")
RESTRICTED_MODEL_ACCESS = ModelAccess(unlocked=False, scope="restricted")
_TABLE_NAME = re.compile(r"^[a-z][a-z0-9_]{0,62}$")


def signup_open() -> bool:
    """Whether public signup is open: ``SIX_SELF_SIGNUP``, narrowed by every extension.

    An extension can only close signup here. A check that raises or answers
    anything but True or False keeps signup closed and is logged.
    """
    if not get_settings().self_signup:
        return False
    checks = [
        (item.name, item.signup_open)
        for item in extensions.loaded()
        if item.signup_open is not None
    ]
    if not checks:
        return True
    with db_session() as session:
        for name, check in checks:
            try:
                answer = check(session)
            except Exception as exc:
                session.rollback()
                logger.error(
                    "extension %r could not tell whether signup is open (%s); it stays closed",
                    name,
                    type(exc).__name__,
                )
                return False
            if answer is not True:
                if answer is not False:
                    logger.error(
                        "extension %r answered %s about open signup; it stays closed",
                        name,
                        type(answer).__name__,
                    )
                return False
    return True


def signup_gated() -> bool:
    """Whether an enabled extension decides about single signup attempts."""
    return any(extension.signup_gate is not None for extension in extensions.loaded())


def signup_allowed(attempt: SignupAttempt) -> bool:
    """Decide one signup attempt: any DENY refuses, else any ALLOW admits, else open signup."""
    gates = [
        (item.name, item.signup_gate)
        for item in extensions.loaded()
        if item.signup_gate is not None
    ]
    allowed = False
    if gates:
        with db_session() as session:
            for name, gate in gates:
                decision = _decide(session, name, gate, attempt)
                if decision is SignupDecision.DENY:
                    return False
                allowed = allowed or decision is SignupDecision.ALLOW
    return allowed or signup_open()


def _decide(
    session: Session,
    name: str,
    gate: Callable[[Session, SignupAttempt], SignupDecision],
    attempt: SignupAttempt,
) -> SignupDecision:
    """Ask one gate; a gate that raises or answers another value refuses the attempt."""
    try:
        decision = gate(session, attempt)
    except Exception as exc:
        session.rollback()
        logger.error(
            "the signup gate of extension %r failed (%s); the signup is refused",
            name,
            type(exc).__name__,
        )
        return SignupDecision.DENY
    if not isinstance(decision, SignupDecision):
        logger.error(
            "the signup gate of extension %r answered %s; the signup is refused",
            name,
            type(decision).__name__,
        )
        return SignupDecision.DENY
    return decision


def login_allowed(session: Session, user: User) -> bool:
    """Whether every enabled extension lets ``user`` sign in now.

    The community asks once the credentials are verified. A check that raises or
    answers anything but True or False refuses the sign-in and is logged.
    """
    for extension in extensions.loaded():
        if extension.login_allowed is None:
            continue
        try:
            answer = extension.login_allowed(session, user)
        except Exception as exc:
            logger.error(
                "the login gate of extension %r failed (%s); the sign-in is refused",
                extension.name,
                type(exc).__name__,
            )
            return False
        if answer is not True:
            if answer is not False:
                logger.error(
                    "the login gate of extension %r answered %s; the sign-in is refused",
                    extension.name,
                    type(answer).__name__,
                )
            return False
    return True


def account_created(session: Session, user: User, origin: AccountOrigin) -> None:
    """Let enabled extensions add their rows for a new account, in its transaction.

    A hook that raises or returns anything but None stops the creation with an
    ``ExtensionError`` that names the extension, and the transaction rolls back.
    """
    for extension in extensions.loaded():
        hook = extension.account_created
        if hook is None:
            continue
        _add_rows(
            extension.name,
            partial(hook, session, user, origin),
            failure=f"take part in creating account {user.id}",
            hook=f"account_created for account {user.id}",
        )


def account_confirmed(session: Session, user: User) -> None:
    """Let enabled extensions add their rows once a confirmation link confirmed an address.

    Runs in the transaction that spends the link, before its session is issued. A
    hook that raises or returns anything but None stops the confirmation with an
    ``ExtensionError`` that names the extension, and the transaction rolls back.
    """
    for extension in extensions.loaded():
        hook = extension.account_confirmed
        if hook is None:
            continue
        _add_rows(
            extension.name,
            partial(hook, session, user),
            failure=f"take part in confirming account {user.id}",
            hook=f"account_confirmed for account {user.id}",
        )


def before_list(session: Session, ctx: AuthContext, collection: ListedCollection) -> None:
    """Let enabled extensions add rows to a workspace list right before it is read.

    Runs in the transaction of the request that lists ``collection``. A hook that
    raises or returns anything but None stops the request with an
    ``ExtensionError`` that names the extension, and the transaction rolls back.
    """
    for extension in extensions.loaded():
        hook = extension.before_list
        if hook is None:
            continue
        _add_rows(
            extension.name,
            partial(hook, session, ctx, collection),
            failure=f"prepare the {collection} of workspace {ctx.org_id}",
            hook=f"before_list for the {collection} of workspace {ctx.org_id}",
        )


def _add_rows(name: str, call: Callable[[], object], *, failure: str, hook: str) -> None:
    """Run one hook that adds rows and answers None; anything else stops the caller."""
    try:
        answer = call()
    except Exception as exc:
        raise ExtensionError(f"extension {name!r} could not {failure}: {exc}") from exc
    if answer is not None:
        if inspect.iscoroutine(answer) or inspect.isgenerator(answer):
            answer.close()
        raise ExtensionError(
            f"extension {name!r} returned {type(answer).__name__} from {hook}; "
            "it adds its rows and returns None"
        )


def model_access(ctx: AuthContext, session: Session | None = None) -> ModelAccess:
    """Which chat models the account may use: what an enabled extension decides, or every one.

    Without a provider no session is opened. A provider decides in a savepoint of
    ``session``, or in a short session of its own, so a failure leaves the
    caller's transaction usable; one that raises or answers something other than
    a ModelAccess keeps the locked models locked.
    """
    provided = extensions.model_access()
    if provided is None:
        return COMMUNITY_MODEL_ACCESS
    name, decide = provided
    if session is None:
        with db_session() as own:
            return _decide_model_access(name, decide, own, ctx)
    return _decide_model_access(name, decide, session, ctx)


def _decide_model_access(
    name: str,
    decide: Callable[[Session, AuthContext], ModelAccess],
    session: Session,
    ctx: AuthContext,
) -> ModelAccess:
    """Ask one provider in a savepoint; a failure or another answer restricts the account."""
    session.flush()
    try:
        with session.begin_nested():
            access = decide(session, ctx)
    except Exception as exc:
        logger.error(
            "the model access of extension %r failed (%s); locked models stay locked",
            name,
            type(exc).__name__,
        )
        return RESTRICTED_MODEL_ACCESS
    if not isinstance(access, ModelAccess):
        logger.error(
            "the model access of extension %r answered %s; locked models stay locked",
            name,
            type(access).__name__,
        )
        return RESTRICTED_MODEL_ACCESS
    return access


def mail_html(layout: MailLayout) -> str | None:
    """The HTML an enabled extension lays a community mail out with, or None for the community's.

    A layout that raises, answers something other than a string or leaves out a
    part of the mail is logged with the extension name, and the community layout
    is used, so the mail still goes out with the community's texts.
    """
    provided = extensions.mail_layout()
    if provided is None:
        return None
    name, render = provided
    try:
        html = render(layout)
    except Exception as exc:
        logger.error(
            "the mail layout of extension %r failed (%s); the community layout is used",
            name,
            type(exc).__name__,
        )
        return None
    if not isinstance(html, str):
        logger.error(
            "the mail layout of extension %r answered %s; the community layout is used",
            name,
            type(html).__name__,
        )
        return None
    missing = [part for part in _MAIL_PARTS if getattr(layout, part) not in html]
    if missing:
        logger.error(
            "the mail layout of extension %r leaves out %s; the community layout is used",
            name,
            ", ".join(missing),
        )
        return None
    return html


def account_fields(session: Session, user: User, payload: Mapping[str, Any]) -> dict[str, Any]:
    """``payload`` with the fields enabled extensions add to ``/auth/me``.

    A field the community or another extension already returns is never replaced.
    """
    merged = dict(payload)
    owners = dict.fromkeys(payload, "the community")
    for extension in extensions.loaded():
        if extension.account_fields is None:
            continue
        try:
            fields = extension.account_fields(session, user)
        except Exception as exc:
            raise ExtensionError(
                f"extension {extension.name!r} could not provide its account fields: {exc}"
            ) from exc
        if not isinstance(fields, Mapping):
            raise ExtensionError(
                f"extension {extension.name!r} returned {type(fields).__name__} "
                "as account fields, not a mapping"
            )
        for key, value in fields.items():
            if not isinstance(key, str):
                raise ExtensionError(
                    f"extension {extension.name!r} returned the account field {key!r}, "
                    "whose name is not a string"
                )
            if key in owners:
                raise ExtensionError(
                    f"extension {extension.name!r} returns the account field {key!r}, "
                    f"which {owners[key]} already returns"
                )
            owners[key] = f"extension {extension.name!r}"
            merged[key] = value
    return merged


def erasure_blocker(session: Session, user: User, org: Org | None) -> ErasureBlocker | None:
    """The first reason an enabled extension gives to refuse this deletion now, if any.

    ``org`` is the locked workspace when its owner deletes it and None when a
    member deletes their account. A check that raises or answers something
    other than ErasureBlocker values blocks the deletion as unavailable.
    """
    for extension in extensions.loaded():
        if extension.erasure_blockers is None:
            continue
        try:
            blockers = tuple(extension.erasure_blockers(session, user, org))
        except Exception as exc:
            logger.error(
                "the erasure check of extension %r failed (%s); the deletion is refused",
                extension.name,
                type(exc).__name__,
            )
            return CHECK_UNAVAILABLE
        if not all(isinstance(blocker, ErasureBlocker) for blocker in blockers):
            logger.error(
                "the erasure check of extension %r answered %s; the deletion is refused",
                extension.name,
                ", ".join(sorted({type(blocker).__name__ for blocker in blockers})),
            )
            return CHECK_UNAVAILABLE
        if blockers:
            return blockers[0]
    return None


def before_erasure(
    session: Session, scope: Literal["workspace", "member"], identifier: int
) -> None:
    """Let enabled extensions erase their rows before anything else of the erasure happens.

    It runs in the erasing transaction before the journal entry is written, so a
    participant that raises or answers anything but None rolls the whole erasure
    back and leaves no journal entry for an erasure that did not happen.
    """
    for extension in extensions.loaded():
        if extension.before_erasure is None:
            continue
        try:
            answer = extension.before_erasure(session, scope, identifier)
        except Exception as exc:
            raise ExtensionError(
                f"extension {extension.name!r} could not erase its rows of "
                f"{scope} {identifier}: {exc}"
            ) from exc
        if answer is not None:
            if inspect.iscoroutine(answer) or inspect.isgenerator(answer):
                answer.close()
            raise ExtensionError(
                f"extension {extension.name!r} returned {type(answer).__name__} from "
                f"before_erasure for {scope} {identifier}; it erases in place and returns None"
            )


def export_tables(
    session: Session,
    user: User,
    *,
    reserved: frozenset[str],
    serialize: Callable[[Mapping[str, Any]], dict[str, Any]],
) -> dict[str, list[dict[str, Any]]]:
    """The tables enabled extensions add to the account export, serialized like community rows.

    ``reserved`` holds every table name the community export can use. A name in
    use or unfit for an archive path, a row that is not a mapping and a value
    that is not JSON stop the export; an empty table is left out, as community
    tables are.
    """
    owners = dict.fromkeys(reserved, "the community")
    tables: dict[str, list[dict[str, Any]]] = {}
    for extension in extensions.loaded():
        if extension.export_tables is None:
            continue
        name = extension.name
        try:
            exported = extension.export_tables(session, user)
        except Exception as exc:
            raise ExtensionError(f"extension {name!r} could not export its tables: {exc}") from exc
        if not isinstance(exported, Mapping):
            raise ExtensionError(
                f"extension {name!r} exported {type(exported).__name__}, not tables by name"
            )
        for table, rows in exported.items():
            if not isinstance(table, str) or not _TABLE_NAME.fullmatch(table):
                raise ExtensionError(
                    f"extension {name!r} exports a table named {table!r}; use a lower-case "
                    "word of letters, digits and underscores"
                )
            if table in owners:
                raise ExtensionError(
                    f"extension {name!r} exports the table {table!r}, "
                    f"which {owners[table]} already exports"
                )
            owners[table] = f"extension {name!r}"
            serialized = _serialized_rows(name, table, rows, serialize)
            if serialized:
                tables[table] = serialized
    return tables


def _serialized_rows(
    name: str,
    table: str,
    rows: object,
    serialize: Callable[[Mapping[str, Any]], dict[str, Any]],
) -> list[dict[str, Any]]:
    """Serialize the rows of one extension table, or fail naming the extension."""
    if isinstance(rows, (str, bytes, Mapping)) or not hasattr(rows, "__iter__"):
        raise ExtensionError(
            f"extension {name!r} exports {type(rows).__name__} as table {table!r}, not rows"
        )
    serialized: list[dict[str, Any]] = []
    try:
        for row in rows:
            if not isinstance(row, Mapping):
                raise ExtensionError(
                    f"extension {name!r} exports a {type(row).__name__} row in table "
                    f"{table!r}, not a mapping"
                )
            serialized.append(serialize(row))
    except ExtensionError:
        raise
    except Exception as exc:
        raise ExtensionError(
            f"extension {name!r} could not export the rows of table {table!r}: {exc}"
        ) from exc
    try:
        json.dumps(serialized)
    except (TypeError, ValueError) as exc:
        raise ExtensionError(
            f"extension {name!r} exports a value in table {table!r} that is not JSON: {exc}"
        ) from exc
    return serialized


def replay_erasure(session: Session, event: ErasureEvent, settings: Settings) -> bool:
    """Replay one journal event of an extension subject; True when it erased something now."""
    declared = extensions.erasure_subjects()
    if event.subject not in declared:
        raise ExtensionError(
            f"erasure event {event.event_id} records the subject {event.subject!r}, which no "
            "enabled extension declares; enable the extension that wrote it in SIX_EXTENSIONS"
        )
    owner, subject = declared[event.subject]
    try:
        erased = subject.replay(session, event, settings)
    except Exception as exc:
        raise ExtensionError(
            f"extension {owner!r} could not replay erasure event {event.event_id} "
            f"({event.subject}): {exc}"
        ) from exc
    if erased is not True and erased is not False:
        raise ExtensionError(
            f"extension {owner!r} answered {erased!r} for erasure event {event.event_id}; "
            "a replay answers True or False"
        )
    return erased
