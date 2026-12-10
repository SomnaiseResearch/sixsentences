"""Install fixture extensions the way a wheel does, so tests use the real discovery.

``extension_site`` gives a test an empty site directory on ``sys.path``. ``install``
writes a ``.dist-info`` with an ``entry_points.txt`` into it, which is what
``importlib.metadata`` finds for an installed package; the extension code itself
comes from ``tests/fixtures/extensions``. Afterwards the fixture removes every
table, module and cached result the extensions left behind, so later tests see
the community alone.
"""

from __future__ import annotations

import importlib
import os
import sys
from collections.abc import Iterator, Mapping
from pathlib import Path

import pytest

from sixsentences_server import extensions
from sixsentences_server.core.db import Base

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "extensions"
SOURCE = Path(__file__).resolve().parents[1] / "src"
PACKAGE = "sample_extension"
SAMPLE = {"sample": "sample_extension:create_extension"}
VARIANTS = {
    name: f"sample_extension.variants:{name}"
    for name in (
        "command_clash",
        "community_deployable",
        "duplicate_operation",
        "echo_commands",
        "echo_routes",
        "failing_commands",
        "internal_router",
        "listed_commands",
        "misnamed",
        "misrouted",
        "missing_migrations",
        "missing_models",
        "not_an_extension",
        "quiet",
        "renamed_parameter",
        "routed_internal_router",
        "rule_clash",
        "schema_tables",
        "shadowed_path",
        "stray_rule",
        "unknown_deployable",
        "unportable_rule",
        "unrouted",
    )
}
HOOK_VARIANTS = {
    name: f"sample_extension.hook_variants:{name}"
    for name in (
        "admitting_gate",
        "async_callable_gate",
        "async_legal_documents",
        "async_participant",
        "async_replay",
        "broken_legal_versions",
        "broken_rows_export",
        "colliding_account_fields",
        "colliding_export",
        "community_exemption",
        "community_subject",
        "echo_account_fields",
        "echo_export",
        "echo_subject",
        "failing_account_fields",
        "failing_blocker",
        "failing_export",
        "failing_legal_documents",
        "failing_participant",
        "failing_replay",
        "failing_signup_check",
        "failing_signup_gate",
        "generator_blockers",
        "leaky_signup_gate",
        "malformed_exemption",
        "malformed_vocabulary",
        "neutral",
        "not_legal_documents",
        "opaque_export",
        "recording_gate",
        "returning_participant",
        "second_legal_documents",
        "secretive_export",
        "uncallable_hook",
        "unsafe_export_name",
        "vague_blocker",
        "vague_replay",
        "vague_signup_check",
        "vague_signup_gate",
    )
}

POLICY_VARIANTS = {
    name: f"sample_extension.policy_variants:{name}"
    for name in (
        "anchored_policy",
        "async_policy",
        "backwards_window",
        "failing_limit",
        "failing_profile",
        "failing_record",
        "half_record",
        "metered_policy",
        "mutating_limit",
        "negative_allowance",
        "neutral_policy",
        "not_a_policy",
        "once_policy",
        "opaque_limit",
        "refused_record",
        "returned_limit",
        "returning_record",
        "second_policy",
        "serialized_policy",
        "successful_limit",
        "vague_allowance",
        "vague_profile",
    )
}

POINT_VARIANTS = {
    name: f"sample_extension.point_variants:{name}"
    for name in (
        "adding_list",
        "async_confirmation",
        "async_creation",
        "async_list",
        "async_login",
        "async_mail_layout",
        "async_model_access",
        "async_notice",
        "breaking_model_access",
        "closing_login",
        "community_scope",
        "delete_scope",
        "failing_confirmation",
        "failing_creation",
        "failing_list",
        "failing_login",
        "failing_mail_layout",
        "failing_model_access",
        "failing_notice",
        "foreign_scope",
        "internal_scope",
        "listed_scopes",
        "locked_models",
        "lossy_mail_layout",
        "malformed_scope",
        "misrouted_scope",
        "neutral_points",
        "recording_confirmation",
        "recording_creation",
        "recording_login",
        "returning_confirmation",
        "returning_creation",
        "returning_list",
        "scoped_route",
        "session_scope",
        "twice_scope",
        "unknown_scope",
        "unsafe_notice",
        "unserved_scope",
        "vague_login",
        "vague_mail_layout",
        "vague_model_access",
        "vague_notice",
        "wordless_model_access",
    )
}


class ExtensionSite:
    """A site directory that tests install fixture extensions into."""

    def __init__(self, root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.root = root
        self._monkeypatch = monkeypatch

    def install(self, distribution: str, entry_points: Mapping[str, str]) -> None:
        """Register ``entry_points`` under the extension group for ``distribution``."""
        info = self.root / f"{distribution.replace('-', '_')}-1.0.dist-info"
        info.mkdir()
        (info / "METADATA").write_text(
            f"Metadata-Version: 2.1\nName: {distribution}\nVersion: 1.0\n", encoding="utf-8"
        )
        lines = [f"[{extensions.ENTRY_POINT_GROUP}]"]
        lines.extend(f"{name} = {target}" for name, target in entry_points.items())
        (info / "entry_points.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
        importlib.invalidate_caches()

    def enable(self, *names: str) -> None:
        """List ``names`` in SIX_EXTENSIONS for this process."""
        self._monkeypatch.setenv("SIX_EXTENSIONS", ",".join(names))
        forget_loaded()

    def environment(self, *names: str, **variables: str) -> dict[str, str]:
        """The environment of a subprocess that sees this site with ``names`` enabled."""
        paths = [str(self.root), str(FIXTURES), str(SOURCE), os.environ.get("PYTHONPATH", "")]
        return {
            **os.environ,
            "PYTHONPATH": os.pathsep.join(path for path in paths if path),
            "SIX_EXTENSIONS": ",".join(names),
            **variables,
        }


def forget_loaded() -> None:
    """Drop the loaded extensions and what was built from them, to read SIX_EXTENSIONS again."""
    from sixsentences_server.api.services import contract_app

    extensions.loaded.cache_clear()
    contract_app.cache_clear()


@pytest.fixture
def extension_site(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[ExtensionSite]:
    root = tmp_path / "site-packages"
    root.mkdir()
    monkeypatch.syspath_prepend(str(FIXTURES))
    monkeypatch.syspath_prepend(str(root))
    community_tables = set(Base.metadata.tables)
    forget_loaded()
    yield ExtensionSite(root, monkeypatch)
    for name in set(Base.metadata.tables) - community_tables:
        Base.metadata.remove(Base.metadata.tables[name])
    for module in [name for name in sys.modules if name.split(".")[0] == PACKAGE]:
        del sys.modules[module]
    forget_loaded()
