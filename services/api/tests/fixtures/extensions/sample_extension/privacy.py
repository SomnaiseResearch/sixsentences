"""Account-data hooks of the sample extension: deletion, erasure, export and the journal."""

from typing import Any, Literal

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from sixsentences_server.extension_api import (
    ErasureBlocker,
    ErasureEvent,
    ErasureSubject,
    Org,
    Settings,
    User,
    append_erasure_event,
    erasure_email_digest,
)

from .models import contacts, notes

HOLD_PREFIX = "hold:"
CONTACT = "sample_contact"
CONTACT_REQUEST = "sample_contact_request"


def erasure_blockers(session: Session, user: User, org: Org | None) -> list[ErasureBlocker]:
    """A workspace that holds a note starting with ``hold:`` cannot be deleted yet."""
    if org is None:
        return []
    held = session.scalar(
        select(notes.c.id)
        .where(notes.c.org_id == org.id, notes.c.body.startswith(HOLD_PREFIX))
        .limit(1)
    )
    return [] if held is None else [ErasureBlocker(409, "sample_note_on_hold")]


def before_erasure(
    session: Session, scope: Literal["workspace", "member"], identifier: int
) -> None:
    """Delete a workspace's notes and its accounts' contact entries, or a member's entries."""
    if scope == "workspace":
        accounts = select(User.id).where(User.org_id == identifier)
        session.execute(delete(contacts).where(contacts.c.user_id.in_(accounts)))
        session.execute(delete(notes).where(notes.c.org_id == identifier))
    else:
        session.execute(delete(contacts).where(contacts.c.user_id == identifier))


def export_tables(session: Session, user: User) -> dict[str, list[dict[str, Any]]]:
    """The account's contact entries, and for an owner the workspace notes."""
    tables = {
        "sample_contacts": [
            dict(row)
            for row in session.execute(
                select(contacts).where(contacts.c.user_id == user.id).order_by(contacts.c.id)
            ).mappings()
        ]
    }
    if user.role == "owner":
        tables["sample_notes"] = [
            dict(row)
            for row in session.execute(
                select(notes).where(notes.c.org_id == user.org_id).order_by(notes.c.id)
            ).mappings()
        ]
    return tables


def erase_contact(session: Session, settings: Settings, email: str) -> bool:
    """Journal the erasure of a contact entry, then delete it; False when there is none."""
    address = email.strip().lower()
    entry = session.scalar(select(contacts.c.id).where(contacts.c.email == address))
    if entry is None:
        return False
    append_erasure_event(settings, subject=CONTACT, reason=CONTACT_REQUEST, email=address)
    session.execute(delete(contacts).where(contacts.c.id == entry))
    return True


def replay_contact(session: Session, event: ErasureEvent, settings: Settings) -> bool:
    """Delete the restored contact entry whose address the event's digest names."""
    for entry, address in session.execute(select(contacts.c.id, contacts.c.email)).all():
        if erasure_email_digest(address, settings) == event.email_digest:
            session.execute(delete(contacts).where(contacts.c.id == entry))
            return True
    return False


CONTACT_SUBJECT = ErasureSubject(CONTACT, replay_contact)
