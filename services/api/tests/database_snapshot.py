"""Save the test database and put it back, the way a backup restore does."""

import os
import re
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL, Connection, make_url

import sixsentences_server.core.db as dbmod

_SAFE_POSTGRES_DATABASE = re.compile(r"^six_pytest_[a-z0-9_]{1,51}$")


@contextmanager
def _postgres_admin_connection() -> Iterator[Connection]:
    """Connect to the opt-in base database that creates and drops test databases."""

    engine = create_engine(
        make_url(os.environ["SIX_TEST_ISOLATED_POSTGRES_URL"]), isolation_level="AUTOCOMMIT"
    )
    try:
        with engine.connect() as connection:
            yield connection
    finally:
        engine.dispose()


class DatabaseSnapshot:
    """Copy the test database aside and put the copy back, as a backup restore does.

    SQLite copies the database file with its online backup API. PostgreSQL
    copies the fixture-owned database into a template database and recreates
    the test database from that template. Both close the application's pooled
    connections first.
    """

    def __init__(self, path: Path) -> None:
        self._path = path
        self._copy = ""

    def save(self) -> None:
        url = self._disconnect()
        if url.get_backend_name() == "sqlite":
            with sqlite3.connect(str(url.database)) as source, sqlite3.connect(self._path) as copy:
                source.backup(copy)
            return
        database = self._owned(url)
        self.discard()
        self._copy = f"{database}_snapshot"
        with _postgres_admin_connection() as admin:
            admin.execute(text(f'CREATE DATABASE "{self._copy}" TEMPLATE "{database}"'))

    def restore(self) -> None:
        url = self._disconnect()
        if url.get_backend_name() == "sqlite":
            with sqlite3.connect(self._path) as copy, sqlite3.connect(str(url.database)) as target:
                copy.backup(target)
            return
        database = self._owned(url)
        if not self._copy:
            raise RuntimeError("restore() needs a snapshot taken with save()")
        with _postgres_admin_connection() as admin:
            admin.execute(text(f'DROP DATABASE "{database}" WITH (FORCE)'))
            admin.execute(text(f'CREATE DATABASE "{database}" TEMPLATE "{self._copy}"'))

    def discard(self) -> None:
        if not self._copy:
            return
        with _postgres_admin_connection() as admin:
            admin.execute(text(f'DROP DATABASE IF EXISTS "{self._copy}" WITH (FORCE)'))
        self._copy = ""

    @staticmethod
    def _disconnect() -> URL:
        engine = dbmod.get_engine()
        engine.dispose()
        return engine.url

    @staticmethod
    def _owned(url: URL) -> str:
        database = url.database or ""
        if not _SAFE_POSTGRES_DATABASE.fullmatch(f"{database}_snapshot"):
            raise RuntimeError("refusing to copy a database not owned by the test fixture")
        return database
