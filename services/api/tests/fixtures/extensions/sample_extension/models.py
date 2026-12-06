"""The table of the sample extension, declared on the community metadata."""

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
