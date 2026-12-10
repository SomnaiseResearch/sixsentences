"""The list hook of the sample extension: a note the first time a workspace opens a list."""

from sqlalchemy import insert, select
from sqlalchemy.orm import Session

from sixsentences_server.extension_api import AuthContext

from .models import notes


def before_list(session: Session, ctx: AuthContext, collection: str) -> None:
    """Keep one note per workspace and list that says it was opened."""
    body = f"opened {collection}"
    seen = session.scalar(
        select(notes.c.id).where(notes.c.org_id == ctx.org_id, notes.c.body == body).limit(1)
    )
    if seen is None:
        session.execute(insert(notes).values(org_id=ctx.org_id, body=body))
