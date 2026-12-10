"""The doctor answers an operator's questions without printing their secrets."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from extension_site import VARIANTS, ExtensionSite
from sqlalchemy import event, text
from typer.testing import CliRunner

from sixsentences_server import extensions
from sixsentences_server.cli import DOCTOR_JSON_FIELDS, app
from sixsentences_server.config import Settings, get_settings
from sixsentences_server.core.db import Base, get_engine, init_db
from sixsentences_server.corpus.duckdb_store import DuckDBCorpus
from sixsentences_server.ops.doctor import (
    _latex_check,
    _mail_check,
    _storage_check,
    failed,
    run_doctor,
)
from sixsentences_server.writer import latex_service


def test_a_configured_deployment_answers_every_question(settings: Settings) -> None:
    init_db()

    checks = {check.name: check for check in run_doctor(settings)}

    assert checks["database"].state == "ok"
    assert "tables" in checks["database"].detail
    assert checks["storage"].state == "ok"
    # A feature nobody configured is off, not broken.
    assert checks["mail"].state == "off"
    assert "registration" in checks["mail"].detail
    # Every question is answered, and none of the answers is a fault.
    assert {check.state for check in checks.values()} <= {"ok", "off"}
    assert all(check.detail for check in checks.values())
    assert failed(list(checks.values())) == []


def test_an_unreachable_mail_host_is_a_failure_with_a_reason(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SIX_SMTP_HOST", "127.0.0.1")
    monkeypatch.setenv("SIX_SMTP_PORT", "1")

    check = _mail_check(Settings())

    assert check.state == "failed"
    assert "127.0.0.1:1" in check.detail


def test_no_configured_secret_reaches_the_output(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An operator has to be able to paste this into an issue."""

    monkeypatch.setenv("SIX_SMTP_HOST", "127.0.0.1")
    monkeypatch.setenv("SIX_SMTP_PORT", "1")
    monkeypatch.setenv("SIX_SMTP_USERNAME", "mail-user-canary")
    monkeypatch.setenv("SIX_SMTP_PASSWORD", "mail-password-canary")
    monkeypatch.setenv("SIX_GEMINI_API_KEY", "gemini-key-canary")
    monkeypatch.setenv("SIX_GEMINI_DATA_PROCESSING_CONFIRMED", "true")
    monkeypatch.setenv("SIX_PUBMED_ENABLED", "true")
    monkeypatch.setenv("SIX_PUBMED_EMAIL", "pubmed-contact-canary@example.org")
    monkeypatch.setenv("SIX_PUBMED_API_KEY", "pubmed-key-canary")
    monkeypatch.setenv("SIX_OPENALEX_API_KEY", "openalex-key-canary")
    init_db()

    rendered = " ".join(f"{check.name} {check.detail}" for check in run_doctor(Settings()))

    for canary in (
        "mail-user-canary",
        "mail-password-canary",
        "gemini-key-canary",
        "pubmed-contact-canary",
        "pubmed-key-canary",
        "openalex-key-canary",
    ):
        assert canary not in rendered
    # The enabled feature is still reported, just without its credential.
    assert "speech" in rendered

    # The machine-readable form is pasted into issues just as often.
    emitted = CliRunner().invoke(app, ["doctor", "--json"]).stdout
    for canary in (
        "mail-user-canary",
        "mail-password-canary",
        "gemini-key-canary",
        "pubmed-contact-canary",
        "pubmed-key-canary",
        "openalex-key-canary",
    ):
        assert canary not in emitted


def test_pubmed_doctor_is_off_ready_or_failed_without_network_access() -> None:
    disabled = Settings(pubmed_enabled=False)
    ready = Settings(pubmed_enabled=True, pubmed_email="operator@example.org")
    invalid = Settings(pubmed_enabled=True, pubmed_email="invalid contact@example.org")

    disabled_check = next(check for check in run_doctor(disabled) if check.name == "PubMed")
    ready_check = next(check for check in run_doctor(ready) if check.name == "PubMed")
    invalid_check = next(check for check in run_doctor(invalid) if check.name == "PubMed")

    assert disabled_check.state == "off"
    assert ready_check.state == "ok"
    assert invalid_check.state == "failed"


def test_json_output_is_the_whole_of_stdout(settings: Settings) -> None:
    """Whatever reads this is parsing it, so nothing else may share the stream."""
    init_db()

    result = CliRunner().invoke(app, ["doctor", "--json"])

    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload
    for entry in payload:
        assert tuple(entry) == DOCTOR_JSON_FIELDS
        assert entry["state"] in {"ok", "off", "failed"}
        assert entry["detail"]
    # The same questions the text table answers, in the same order.
    assert [entry["name"] for entry in payload] == [check.name for check in run_doctor(settings)]


def test_json_output_keeps_the_exit_code(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A monitor reads both the body and the status."""
    monkeypatch.setenv("SIX_SMTP_HOST", "127.0.0.1")
    monkeypatch.setenv("SIX_SMTP_PORT", "1")
    # The command reads its own settings, and they are cached.
    get_settings.cache_clear()
    init_db()

    result = CliRunner().invoke(app, ["doctor", "--json"])

    assert result.exit_code == 1
    payload = json.loads(result.stdout)
    assert [entry for entry in payload if entry["state"] == "failed"]


def test_the_text_table_is_what_it_was(settings: Settings) -> None:
    """--json is an addition; the format people read must not move."""
    init_db()

    result = CliRunner().invoke(app, ["doctor"])
    checks = run_doctor(settings)
    width = max(len(check.name) for check in checks)
    expected = [
        f"{ {'ok': 'ok', 'off': 'off', 'failed': 'FAIL'}[check.state]:>4}  "
        f"{check.name:<{width}}  {check.detail}"
        for check in checks
    ]

    assert result.exit_code == 0
    assert result.stdout.splitlines() == [*expected, "", "Every configured feature answered."]


def test_unwritable_storage_is_reported_rather_than_raised(tmp_path: Path) -> None:
    blocker = tmp_path / "not-a-directory"
    blocker.write_text("", encoding="utf-8")

    check = _storage_check(blocker / "data")

    assert check.state == "failed"
    assert "not writable" in check.detail


def _latex_client(monkeypatch: pytest.MonkeyPatch, handler) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setattr(
        latex_service,
        "_internal_client",
        lambda: httpx.Client(transport=httpx.MockTransport(handler)),
    )


def test_latex_reports_a_ready_service(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []

    def ready(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(200, json={"status": "ready"})

    _latex_client(monkeypatch, ready)
    check = _latex_check(Settings(latex_service_url="http://latex:8080"))
    assert (check.state, check.detail) == ("ok", "the LaTeX service compiles manuscripts")
    assert seen == ["http://latex:8080/readyz"]


@pytest.mark.parametrize(
    ("handler", "reason"),
    [
        (lambda request: httpx.Response(503, json={"error": "not_ready"}), "not ready (HTTP 503)"),
        (
            lambda request: (_ for _ in ()).throw(httpx.ConnectError("refused", request=request)),
            "unreachable (ConnectError)",
        ),
    ],
)
def test_latex_names_why_the_service_cannot_compile(
    monkeypatch: pytest.MonkeyPatch,
    handler,
    reason: str,  # type: ignore[no-untyped-def]
) -> None:
    _latex_client(monkeypatch, handler)
    check = _latex_check(Settings(latex_service_url="http://latex:8080"))
    assert check.state == "failed"
    assert check.detail == f"the LaTeX service is {reason}"


def test_latex_without_a_service_reports_the_local_engine(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "shutil.which", lambda name: "/usr/bin/tectonic" if name == "tectonic" else None
    )
    assert _latex_check(Settings(latex_service_url="", tectonic_cmd="tectonic")).state == "ok"
    missing = _latex_check(Settings(latex_service_url="", tectonic_cmd="no-such-engine"))
    assert missing.state == "off"
    assert "cannot compile" in missing.detail


def test_literature_search_reports_the_index_it_would_use(settings: Settings) -> None:
    def literature(current: Settings) -> tuple[str, str]:
        check = next(c for c in run_doctor(current) if c.name == "literature search")
        return check.state, check.detail

    settings.openalex_api_key = ""
    state, detail = literature(settings)
    assert state == "off"
    assert "SIX_OPENALEX_API_KEY" in detail

    settings.openalex_api_key = "synthetic-openalex-key"
    state, detail = literature(settings)
    assert state == "ok"
    assert "OpenAlex live" in detail
    assert "synthetic-openalex-key" not in detail


def test_literature_search_prefers_an_installed_snapshot(
    corpus: DuckDBCorpus, settings: Settings
) -> None:
    check = next(c for c in run_doctor(settings) if c.name == "literature search")
    assert check.state == "ok"
    assert corpus.version().version in check.detail


def _with_schema_tables(extension_site: ExtensionSite) -> None:
    """Enable the fixture extension whose one table lives in the schema ``sample_schema``."""
    extension_site.install("sample-variants", VARIANTS)
    extension_site.enable("schema_tables")
    extensions.loaded()


def _create_schema(path: Path) -> None:
    """Create ``sample_schema``: a schema on PostgreSQL, an attached database on SQLite."""
    engine = get_engine()
    if engine.dialect.name != "sqlite":
        with engine.begin() as connection:
            connection.execute(text("CREATE SCHEMA IF NOT EXISTS sample_schema"))
        return

    @event.listens_for(engine, "connect")
    def _attach(dbapi_connection, _record) -> None:  # type: ignore[no-untyped-def]
        dbapi_connection.execute("ATTACH DATABASE ? AS sample_schema", (str(path),))

    engine.dispose()


def test_extension_tables_in_a_schema_of_their_own_are_found(
    settings: Settings, extension_site: ExtensionSite, tmp_path: Path
) -> None:
    _with_schema_tables(extension_site)
    _create_schema(tmp_path / "sample_schema.db")
    init_db()

    database = run_doctor(settings)[0]

    assert "sample_schema.sample_archive" in Base.metadata.tables
    assert (database.name, database.state) == ("database", "ok")
    assert database.detail == f"reachable with all {len(Base.metadata.tables)} tables"


def test_a_missing_extension_table_is_named_with_its_schema(
    settings: Settings, extension_site: ExtensionSite, tmp_path: Path
) -> None:
    _with_schema_tables(extension_site)
    _create_schema(tmp_path / "sample_schema.db")
    init_db()
    with get_engine().begin() as connection:
        connection.execute(text("DROP TABLE sample_schema.sample_archive"))

    database = run_doctor(settings)[0]

    assert (database.state, database.detail) == (
        "failed",
        f"1 of {len(Base.metadata.tables)} tables are missing, starting with "
        "'sample_schema.sample_archive'; run the migrations",
    )


def test_a_schema_the_database_lacks_holds_no_tables(
    settings: Settings, extension_site: ExtensionSite
) -> None:
    _with_schema_tables(extension_site)
    community = [table for table in Base.metadata.sorted_tables if table.schema is None]
    Base.metadata.create_all(get_engine(), tables=community)

    database = run_doctor(settings)[0]

    assert (database.state, database.detail) == (
        "failed",
        f"1 of {len(Base.metadata.tables)} tables are missing, starting with "
        "'sample_schema.sample_archive'; run the migrations",
    )
