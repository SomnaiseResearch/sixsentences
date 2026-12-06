"""The tables of the sample extension, declared on the community metadata."""

from sqlalchemy import Column, ForeignKey, Integer, String, Table

from sixsentences_server.extension_api import Base

notes = Table(
    "sample_notes",
    Base.metadata,
    Column("id", Integer, primary_key=True),
    Column(
        "org_id", Integer, ForeignKey("orgs.id", ondelete="CASCADE"), nullable=False, index=True
    ),
    Column("body", String(200), nullable=False),
)

contacts = Table(
    "sample_contacts",
    Base.metadata,
    Column("id", Integer, primary_key=True),
    Column("email", String(320), nullable=False, unique=True),
    Column("user_id", Integer, ForeignKey("users.id"), nullable=True, index=True),
)
