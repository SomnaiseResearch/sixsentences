"""Pytest processes in one working tree keep their data apart without a SIX_DATA_DIR."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from _pytest_data_dir import isolate_data_dir

SERVICE = Path(__file__).resolve().parents[1]
REPORTER = """
import os


def pytest_collection_finish(session):
    print("data directory: " + os.environ.get("SIX_DATA_DIR", ""))
"""


def test_an_unset_data_directory_gets_a_new_one_and_a_set_one_stays(tmp_path: Path) -> None:
    unset: dict[str, str] = {}
    blank = {"SIX_DATA_DIR": "  "}
    chosen = {"SIX_DATA_DIR": str(tmp_path)}

    first = isolate_data_dir(unset)
    second = isolate_data_dir(blank)

    try:
        assert first is not None and second is not None and first != second
        assert first.is_dir() and second.is_dir()
        assert (unset["SIX_DATA_DIR"], blank["SIX_DATA_DIR"]) == (str(first), str(second))
        assert isolate_data_dir(chosen) is None
        assert chosen == {"SIX_DATA_DIR": str(tmp_path)}
    finally:
        for directory in (first, second):
            if directory is not None:
                directory.rmdir()


def test_concurrent_collections_use_their_own_data_directories(tmp_path: Path) -> None:
    (tmp_path / "report_data_dir.py").write_text(REPORTER, encoding="utf-8")
    environment = {
        name: value
        for name, value in os.environ.items()
        if name not in {"SIX_DATA_DIR", "SIX_DATABASE_URL", "PYTEST_ADDOPTS"}
    }
    paths = [str(tmp_path), str(SERVICE / "src"), environment.get("PYTHONPATH", "")]
    environment["PYTHONPATH"] = os.pathsep.join(path for path in paths if path)
    command = [
        sys.executable,
        "-m",
        "pytest",
        "-q",
        "-s",
        "-p",
        "no:cacheprovider",
        "-p",
        "report_data_dir",
        "--collect-only",
        "tests/test_community_boundary.py",
    ]

    runs = [
        subprocess.Popen(
            command,
            cwd=SERVICE,
            env=environment,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        for _ in range(2)
    ]
    outputs = [run.communicate(timeout=300)[0] for run in runs]

    assert [run.returncode for run in runs] == [0, 0], outputs
    reported = [
        line.removeprefix("data directory: ")
        for output in outputs
        for line in output.splitlines()
        if line.startswith("data directory: ")
    ]
    assert len(reported) == 2 and reported[0] != reported[1], outputs
    for directory in reported:
        assert Path(directory).name.startswith("six-pytest-data-")
        assert not Path(directory).exists()
