"""Run the hooks of enabled extensions that need a session, with their failure rules.

Hooks run in the order of ``SIX_EXTENSIONS``. Gates fail closed: a signup check
or gate that raises or answers something other than the documented values
refuses the signup, and an erasure blocker that raises blocks the deletion; the
log names the extension and the exception type, never the attempt or the
exception text. Hooks that add or remove data never lose it quietly: account
fields, export tables, erasure participants and journal replays that raise,
collide or answer the wrong shape stop the request or the command with an
``ExtensionError`` that names the extension, and the transaction they ran in is
rolled back. Without enabled extensions every function here returns the
community decision without opening a session.
"""

from __future__ import annotations

import inspect
import json
import logging
import re
from collections.abc import Callable, Mapping
from typing import Any, Literal

from sqlalchemy.orm import Session

from sixsentences_server import extensions
from sixsentences_server.config import Settings, get_settings
from sixsentences_server.core.db import Org, User, db_session
from sixsentences_server.extensions import (
    ErasureBlocker,
    ExtensionError,
    SignupAttempt,
    SignupDecision,
)
from sixsentences_server.ops.erasure_ledger import ErasureEvent

logger = logging.getLogger(__name__)

CHECK_UNAVAILABLE = ErasureBlocker(503, "erasure_check_unavailable")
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
