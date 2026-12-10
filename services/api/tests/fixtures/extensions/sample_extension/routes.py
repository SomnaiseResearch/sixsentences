"""Sample routes: notes and contacts on the sample deployable, a greeting on identity."""

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import insert, select

from sixsentences_server.extension_api import (
    AppContext,
    AuthContext,
    db_session,
    require_auth,
    require_session,
)

from .models import contacts, notes


class NoteIn(BaseModel):
    """One note to store for the caller's workspace."""

    body: str = Field(min_length=1, max_length=200)


def build_notes_router(ctx: AppContext) -> APIRouter:
    """Workspace notes and the contact list, kept in the extension's own tables."""
    router = APIRouter(dependency_overrides_provider=ctx.app)

    @router.get("/sample/notes")
    def list_notes(auth: AuthContext = Depends(require_auth)) -> list[str]:
        """The notes of the caller's workspace, oldest first; API keys may read them too."""
        with db_session() as session:
            query = select(notes.c.body).where(notes.c.org_id == auth.org_id).order_by(notes.c.id)
            return list(session.scalars(query))

    @router.post("/sample/notes", status_code=201)
    def add_note(note: NoteIn, auth: AuthContext = Depends(require_session)) -> dict[str, str]:
        """Store one note for the caller's workspace."""
        with db_session() as session:
            session.execute(insert(notes).values(org_id=auth.org_id, body=note.body))
        return {"body": note.body}

    @router.post("/sample/contacts", status_code=201)
    def add_contact(auth: AuthContext = Depends(require_session)) -> dict[str, str]:
        """Put the caller's address on the contact list."""
        with db_session() as session:
            session.execute(insert(contacts).values(email=auth.email, user_id=auth.user_id))
        return {"email": auth.email}

    return router


def build_greeting_router(ctx: AppContext) -> APIRouter:
    """A public route on the community identity deployable."""
    router = APIRouter(dependency_overrides_provider=ctx.app)

    @router.get("/auth/sample-greeting")
    def greeting() -> dict[str, str]:
        """Answer without authentication."""
        return {"greeting": "hello from the sample extension"}

    return router
