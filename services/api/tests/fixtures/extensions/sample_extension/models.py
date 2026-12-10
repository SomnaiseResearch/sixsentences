"""The tables of the sample extension, declared on the community metadata."""

from sqlalchemy import Column, DateTime, Float, ForeignKey, Integer, String, Table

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

allowances = Table(
    "sample_allowances",
    Base.metadata,
    Column("org_id", Integer, ForeignKey("orgs.id", ondelete="CASCADE"), primary_key=True),
    Column("extra_units", Integer, nullable=False, default=0),
    Column("extra_spend_usd", Float, nullable=False, default=0.0),
)

accounts = Table(
    "sample_accounts",
    Base.metadata,
    Column("user_id", Integer, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
    Column("origin", String(16), nullable=False),
    Column("expires_at", DateTime(timezone=True), nullable=True),
)
