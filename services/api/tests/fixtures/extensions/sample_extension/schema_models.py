"""A table in a schema of its own, where an extension on PostgreSQL may keep its tables."""

from sqlalchemy import Column, Integer, String, Table

from sixsentences_server.extension_api import Base

SCHEMA = "sample_schema"

archive = Table(
    "sample_archive",
    Base.metadata,
    Column("id", Integer, primary_key=True),
    Column("label", String(40), nullable=False),
    schema=SCHEMA,
)
