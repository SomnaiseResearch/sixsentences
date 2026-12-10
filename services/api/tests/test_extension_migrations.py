"""Extension tables migrate as an Alembic branch of their own beside the community chain."""

from __future__ import annotations

import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from extension_site import SAMPLE, ExtensionSite
from sqlalchemy import create_engine, inspect, text

from sixsentences_server.config import Settings
from sixsentences_server.core.db import Base
from sixsentences_server.extensions import ExtensionError
from sixsentences_server.migrations import alembic_config

SERVICE = Path(__file__).resolve().parents[1]
INI = SERVICE / "alembic.ini"
COMMUNITY_HEAD = ScriptDirectory.from_config(Config(str(INI))).get_current_head()
UPGRADE = ["-c", "import sys; from sixsentences_server.cli import app; sys.exit(app())"]


def _python(
    arguments: list[str], environment: Mapping[str, str]
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, *arguments],
        cwd=SERVICE,
        env=dict(environment),
        check=False,
        capture_output=True,
        text=True,
    )


def _versions(url: str) -> set[str]:
    engine = create_engine(url)
    try:
        with engine.connect() as connection:
            return set(connection.scalars(text("SELECT version_num FROM alembic_version")))
    finally:
        engine.dispose()


def test_without_extensions_alembic_sees_the_community_chain_only(
    extension_site: ExtensionSite,
) -> None:
    extension_site.install("sample-extension", SAMPLE)
    extension_site.enable()
    config = alembic_config(INI)

    assert config.get_main_option("version_locations") is None
    assert ScriptDirectory.from_config(config).get_heads() == [COMMUNITY_HEAD]


def test_an_extension_branch_joins_the_community_head(extension_site: ExtensionSite) -> None:
    extension_site.install("sample-extension", SAMPLE)
    extension_site.enable("sample")
    script = ScriptDirectory.from_config(alembic_config(INI))
    branch = script.get_revision("sample_0001")

    assert sorted(script.get_heads()) == [COMMUNITY_HEAD, "sample_0004"]
    assert branch is not None and branch.branch_labels == {"sample"}
    assert {
        "sample_notes",
        "sample_contacts",
        "sample_allowances",
        "sample_accounts",
    } <= set(Base.metadata.tables)


def test_db_upgrade_without_extensions_matches_alembic_upgrade_head(
    tmp_path: Path, extension_site: ExtensionSite
) -> None:
    schemas = {}
    for name, command in (
        ("alembic", ["-m", "alembic", "upgrade", "head"]),
        ("six", [*UPGRADE, "db", "upgrade"]),
    ):
        url = f"sqlite:///{tmp_path / name}.db"
        result = _python(
            command, extension_site.environment(SIX_DATABASE_URL=url, SIX_DATA_DIR=str(tmp_path))
        )
        assert result.returncode == 0, result.stderr
        engine = create_engine(url)
        with engine.connect() as connection:
            schemas[name] = connection.execute(
                text("SELECT type, name, tbl_name, sql FROM sqlite_master ORDER BY type, name")
            ).all()
        engine.dispose()
        assert _versions(url) == {COMMUNITY_HEAD}
        if name == "six":
            assert result.stdout == f"database schema at {COMMUNITY_HEAD}\n"

    assert schemas["six"] == schemas["alembic"]


def test_db_upgrade_migrates_every_extension_branch(
    settings: Settings, extension_site: ExtensionSite
) -> None:
    extension_site.install("sample-extension", SAMPLE)
    environment = extension_site.environment("sample")

    first = _python([*UPGRADE, "db", "upgrade"], environment)
    again = _python([*UPGRADE, "db", "upgrade"], environment)
    counted = _python([*UPGRADE, "sample", "count-notes"], environment)

    assert first.returncode == 0, first.stderr
    assert first.stdout == f"database schema at {COMMUNITY_HEAD}, sample_0004\n"
    assert again.returncode == 0, again.stderr
    assert again.stdout == first.stdout
    assert counted.returncode == 0, counted.stderr
    assert counted.stdout == "0\n"
    assert _versions(settings.database_url) == {COMMUNITY_HEAD, "sample_0004"}
    engine = create_engine(settings.database_url)
    try:
        inspector = inspect(engine)
        tables = set(inspector.get_table_names())
        foreign_keys = {
            table: inspector.get_foreign_keys(table)
            for table in ("sample_notes", "sample_contacts", "sample_allowances", "sample_accounts")
        }
    finally:
        engine.dispose()
    assert tables == {
        *Base.metadata.tables,
        "alembic_version",
        "sample_notes",
        "sample_contacts",
        "sample_allowances",
        "sample_accounts",
    }
    assert {
        table: [(key["referred_table"], key["referred_columns"]) for key in keys]
        for table, keys in foreign_keys.items()
    } == {
        "sample_notes": [("orgs", ["id"])],
        "sample_contacts": [("users", ["id"])],
        "sample_allowances": [("orgs", ["id"])],
        "sample_accounts": [("users", ["id"])],
    }


def test_db_upgrade_adopts_a_table_init_db_created_before_its_revision(
    settings: Settings, extension_site: ExtensionSite
) -> None:
    extension_site.install("sample-extension", SAMPLE)
    community = _python(["-m", "alembic", "upgrade", "head"], extension_site.environment())
    created = _python([*UPGRADE, "db", "init"], extension_site.environment("sample"))
    upgraded = _python([*UPGRADE, "db", "upgrade"], extension_site.environment("sample"))

    for result in (community, created, upgraded):
        assert result.returncode == 0, result.stderr
    assert _versions(settings.database_url) == {COMMUNITY_HEAD, "sample_0004"}


def test_extension_branches_need_a_path_separator_alembic_can_split(
    tmp_path: Path, extension_site: ExtensionSite
) -> None:
    extension_site.install("sample-extension", SAMPLE)
    extension_site.enable("sample")
    ini = tmp_path / "alembic.ini"
    ini.write_text(f"[alembic]\nscript_location = {SERVICE / 'alembic'}\n", encoding="utf-8")

    with pytest.raises(ExtensionError, match="has to set path_separator = os"):
        alembic_config(ini)


def test_alembic_upgrade_head_refuses_to_leave_an_extension_branch_behind(
    tmp_path: Path, extension_site: ExtensionSite
) -> None:
    extension_site.install("sample-extension", SAMPLE)
    url = f"sqlite:///{tmp_path / 'partial.db'}"

    result = _python(
        ["-m", "alembic", "upgrade", "head"],
        extension_site.environment("sample", SIX_DATABASE_URL=url, SIX_DATA_DIR=str(tmp_path)),
    )

    assert result.returncode != 0
    assert (
        "leaves out the migrations of sample; migrate with `six-community db upgrade`"
        in result.stderr
    )
    engine = create_engine(url)
    try:
        assert inspect(engine).get_table_names() == []
    finally:
        engine.dispose()
