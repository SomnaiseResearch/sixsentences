"""Whoever changes this tree has to be able to rewrite its manifest."""

from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path
from types import ModuleType

import pytest


def _load_audit() -> ModuleType:
    path = Path(__file__).resolve().parents[1] / "scripts" / "audit_community_export.py"
    spec = importlib.util.spec_from_file_location("audit_community_export", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


AUDIT = _load_audit()


def _tree(root: Path, content: str) -> None:
    """Write a minimal tree whose manifest matches it exactly."""

    (root / "kept.txt").write_text(content, encoding="utf-8")
    digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
    (root / AUDIT.MANIFEST_NAME).write_text(
        json.dumps(
            {
                "files": [
                    {
                        "bytes": len(content.encode("utf-8")),
                        "mode": "0644",
                        "path": "kept.txt",
                        "sha256": digest,
                    }
                ],
                "format": 1,
                "namespace": "sixsentences_server",
                "source_commit": AUDIT.EXPECTED_SOURCE_COMMIT,
            },
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )


def test_a_changed_file_is_reported_with_the_command_that_fixes_it(tmp_path: Path) -> None:
    _tree(tmp_path, "before\n")
    AUDIT.verify_manifest(tmp_path, AUDIT.included_files(tmp_path))

    (tmp_path / "kept.txt").write_text("after\n", encoding="utf-8")

    with pytest.raises(RuntimeError) as failure:
        AUDIT.verify_manifest(tmp_path, AUDIT.included_files(tmp_path))

    # A contributor who has never seen this manifest reads the failure, not the
    # script: the message has to name the way out.
    assert "kept.txt" in str(failure.value)
    assert "--refresh-manifest" in str(failure.value)


def test_refreshing_records_the_tree_and_names_what_it_recorded(tmp_path: Path) -> None:
    _tree(tmp_path, "before\n")
    (tmp_path / "kept.txt").write_text("after\n", encoding="utf-8")
    (tmp_path / "added.txt").write_text("new\n", encoding="utf-8")

    changed = AUDIT.refresh_manifest(tmp_path, AUDIT.included_files(tmp_path))

    assert changed == ("added:added.txt", "changed:kept.txt")
    AUDIT.verify_manifest(tmp_path, AUDIT.included_files(tmp_path))


def test_refreshing_keeps_the_export_identity(tmp_path: Path) -> None:
    """The refreshed manifest still names the export it descends from."""

    _tree(tmp_path, "before\n")
    AUDIT.refresh_manifest(tmp_path, AUDIT.included_files(tmp_path))
    payload = json.loads((tmp_path / AUDIT.MANIFEST_NAME).read_text(encoding="utf-8"))

    assert payload["source_commit"] == AUDIT.EXPECTED_SOURCE_COMMIT
    assert payload["format"] == 1


PINNED_TREE = {
    "Dockerfile": (
        "FROM python:3.12-slim@sha256:" + "a" * 64 + "\n"
        "FROM --platform=$BUILDPLATFORM golang:1.26.11 AS build\n"
        "COPY src ./src\n"
    ),
    "compose.yaml": (
        "services:\n  postgres:\n    image: postgres:17.6-alpine\n"
        "  api:\n    image: ${SIX_API_IMAGE:-community-api:local}\n"
    ),
    "pyproject.toml": (
        '[project]\nversion = "0.2.0"\n'
        'dependencies = [\n    "pypdf==6.21.4",\n    "psycopg[binary]==3.3.5",\n]\n'
        '[project.optional-dependencies]\ndev = ["mypy==2.4.1", "ruff==0.17.6"]\n'
    ),
    "uv.lock": 'version = 1\n[[package]]\nname = "pypdf"\nversion = "6.21.4"\n',
}


def _pinned_tree(root: Path) -> None:
    """Write a tree with every kind of pin and the manifest that belongs to it."""

    _tree(root, "kept\n")
    for name, content in PINNED_TREE.items():
        (root / name).write_text(content, encoding="utf-8")
    AUDIT.refresh_manifest(root, AUDIT.included_files(root))


@pytest.mark.parametrize(
    ("name", "old", "new"),
    [
        ("pyproject.toml", "pypdf==6.21.4", "pypdf==7.2.0"),
        ("pyproject.toml", "psycopg[binary]==3.3.5", "psycopg[binary]==3.10.0"),
        ("pyproject.toml", "mypy==2.4.1", "mypy==2.5.0"),
        ("uv.lock", 'version = "6.21.4"', 'version = "7.2.0"'),
        ("Dockerfile", "a" * 64, "b" * 64),
        ("Dockerfile", "python:3.12-slim", "python:3.12.14-slim"),
        ("Dockerfile", "golang:1.26.11", "golang:1.26.12"),
        ("compose.yaml", "postgres:17.6-alpine", "postgres:17.8-alpine"),
    ],
)
def test_an_updated_version_needs_no_new_manifest(
    tmp_path: Path, name: str, old: str, new: str
) -> None:
    _pinned_tree(tmp_path)
    content = PINNED_TREE[name]
    assert old in content

    (tmp_path / name).write_text(content.replace(old, new), encoding="utf-8")

    AUDIT.verify_manifest(tmp_path, AUDIT.included_files(tmp_path))


@pytest.mark.parametrize(
    ("name", "old", "new"),
    [
        ("pyproject.toml", '"pypdf==6.21.4",', '"pypdf==6.21.4",\n    "stowaway==1.0.0",'),
        ("pyproject.toml", "pypdf==", "pypdf2=="),
        ("pyproject.toml", "pypdf==6.21.4", "pypdf>=6.21.4"),
        ("pyproject.toml", "pypdf==6.21.4", "pypdf==6.21.4; python_version < '3.13'"),
        ("pyproject.toml", 'version = "0.2.0"', 'version = "0.3.0"'),
        ("Dockerfile", "python:3.12-slim", "pythons:3.12-slim"),
        ("Dockerfile", "python:3.12-slim", "python:5000/slim"),
        ("Dockerfile", "COPY src ./src", "COPY . ."),
        ("compose.yaml", "image: postgres:", "image: example/postgres:"),
        ("compose.yaml", "community-api:local", "other-api:local"),
    ],
)
def test_anything_but_a_version_still_needs_a_new_manifest(
    tmp_path: Path, name: str, old: str, new: str
) -> None:
    _pinned_tree(tmp_path)
    content = PINNED_TREE[name]
    assert old in content

    (tmp_path / name).write_text(content.replace(old, new), encoding="utf-8")

    with pytest.raises(RuntimeError, match=f"manifest:file-set-or-hash:{name}"):
        AUDIT.verify_manifest(tmp_path, AUDIT.included_files(tmp_path))


def test_a_missing_lockfile_is_reported(tmp_path: Path) -> None:
    _pinned_tree(tmp_path)
    (tmp_path / "uv.lock").unlink()

    with pytest.raises(RuntimeError, match=r"manifest:file-set-or-hash:uv\.lock"):
        AUDIT.verify_manifest(tmp_path, AUDIT.included_files(tmp_path))


def test_local_virtualenv_directories_are_ignored(tmp_path: Path) -> None:
    _tree(tmp_path, "before\n")
    baseline = [path.relative_to(tmp_path) for path in AUDIT.included_files(tmp_path)]

    for dirname in (".venv", "venv"):
        bindir = tmp_path / dirname / "bin"
        bindir.mkdir(parents=True)
        (bindir / "python").symlink_to("/usr/bin/python3")

    assert [path.relative_to(tmp_path) for path in AUDIT.included_files(tmp_path)] == baseline


def test_symlink_outside_ignored_directories_is_rejected(tmp_path: Path) -> None:
    _tree(tmp_path, "before\n")
    (tmp_path / "linked.txt").symlink_to(tmp_path / "kept.txt")

    with pytest.raises(RuntimeError, match=r"^symlink:linked\.txt$"):
        AUDIT.included_files(tmp_path)
