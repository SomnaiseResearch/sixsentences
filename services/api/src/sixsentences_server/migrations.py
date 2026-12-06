"""Schema migrations: the community Alembic chain plus one branch per enabled extension.

``six-community db upgrade`` runs them. Without extensions it applies exactly
what ``alembic upgrade head`` applies. With extensions it adds the version
directory of each one that has migrations and upgrades every head, so the
``alembic_version`` table holds the community head and one head per branch.
"""

from __future__ import annotations

import os
from pathlib import Path

import alembic.command
from alembic.config import Config
from alembic.script import ScriptDirectory

from sixsentences_server import extensions
from sixsentences_server.extensions import ExtensionError


def alembic_config(path: Path) -> Config:
    """Read the Alembic configuration at ``path`` and add every extension branch.

    Extra version directories need ``path_separator = os`` in the file, as the
    community ``alembic.ini`` sets it.
    """
    config = Config(str(path))
    branches = [str(directory) for _name, directory in _branches()]
    if branches:
        if config.get_main_option("path_separator") != "os":
            raise ExtensionError(f"{path} has to set path_separator = os to add extension branches")
        locations = [*_version_locations(config), *branches]
        config.set_main_option(
            "version_locations",
            os.pathsep.join(location.replace("%", "%%") for location in locations),
        )
    return config


def upgrade(path: Path) -> tuple[str, ...]:
    """Apply every pending migration and return the heads the database is now at.

    Without an extension branch this is exactly ``alembic upgrade head``.
    """
    config = alembic_config(path)
    alembic.command.upgrade(config, "heads" if _branches() else "head")
    return tuple(sorted(ScriptDirectory.from_config(config).get_heads()))


def prepare_extension_branches(script: ScriptDirectory) -> None:
    """Load the enabled extensions into an Alembic run described by ``script``.

    Loading adds their tables to the community metadata, which autogenerate
    compares with the database. A run without the version directory of an
    enabled extension is refused: it would leave that branch behind while the
    application, whose ``init_db`` creates missing tables, could create the
    branch's tables outside Alembic.
    """
    locations = script.version_locations or [str(Path(script.dir, "versions"))]
    configured = {Path(location).resolve() for location in locations}
    missing = [name for name, directory in _branches() if directory.resolve() not in configured]
    if missing:
        raise ExtensionError(
            f"this Alembic run leaves out the migrations of {', '.join(missing)}; "
            "migrate with `six-community db upgrade`"
        )


def _branches() -> tuple[tuple[str, Path], ...]:
    """The name and version directory of every enabled extension with migrations."""
    return tuple(
        (extension.name, Path(extension.migrations))
        for extension in extensions.loaded()
        if extension.migrations is not None
    )


def _version_locations(config: Config) -> list[str]:
    """The version directories ``config`` names, or the default of its script location."""
    configured = config.get_version_locations_list()
    if configured:
        return configured
    return [str(Path(config.get_main_option("script_location", "")) / "versions")]
