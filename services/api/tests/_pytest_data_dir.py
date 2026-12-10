"""Give every pytest process a data directory of its own unless SIX_DATA_DIR names one.

Test modules import ``api/app.py``, which builds an application and creates the
database tables under the data directory while pytest collects. Without this,
two processes in one working tree, such as the shards of ``--shard-count``, both
create the default SQLite database under ``./data`` at the same moment and one
of them fails. The directory is removed when the process ends.
"""

from __future__ import annotations

import os
import shutil
import tempfile
from collections.abc import MutableMapping
from pathlib import Path

import pytest

_CREATED = pytest.StashKey[Path]()


def isolate_data_dir(environ: MutableMapping[str, str]) -> Path | None:
    """Point ``SIX_DATA_DIR`` at a new directory unless it is set; return what was created."""
    if environ.get("SIX_DATA_DIR", "").strip():
        return None
    directory = Path(tempfile.mkdtemp(prefix="six-pytest-data-"))
    environ["SIX_DATA_DIR"] = str(directory)
    return directory


@pytest.hookimpl(tryfirst=True)
def pytest_configure(config: pytest.Config) -> None:
    created = isolate_data_dir(os.environ)
    if created is not None:
        config.stash[_CREATED] = created
        from sixsentences_server.config import get_settings

        get_settings.cache_clear()


def pytest_unconfigure(config: pytest.Config) -> None:
    created = config.stash.get(_CREATED, None)
    if created is not None:
        if os.environ.get("SIX_DATA_DIR") == str(created):
            del os.environ["SIX_DATA_DIR"]
        shutil.rmtree(created, ignore_errors=True)
