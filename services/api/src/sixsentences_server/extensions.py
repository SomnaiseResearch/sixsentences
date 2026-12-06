"""Operator-installed extensions: discovery and the contributions they declare.

An extension is a separately installed Python package that registers a factory
under the ``sixsentences.extensions`` entry point group. It is loaded only when
its name is listed in ``SIX_EXTENSIONS``. Without that setting nothing is
discovered or imported, and the community behaves as if this module did not
exist.

An extension can add routers to a deployable, deployables of its own, gateway
rules for its paths, command groups under ``six-community``, and tables with an
Alembic branch of their own. The modules that consume a contribution check it
there: ``api/gateway.py`` the deployables and rules, ``api/services.py`` the
routers, ``cli.py`` the command groups and ``migrations.py`` the branches.
Extensions import community internals only through ``extension_api``.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from functools import lru_cache
from importlib import import_module
from importlib.metadata import EntryPoint, entry_points
from pathlib import Path
from typing import TYPE_CHECKING

from sixsentences_server.config import ExtensionSettings

if TYPE_CHECKING:
    import typer
    from fastapi import APIRouter

    from sixsentences_server.api.context import AppContext
    from sixsentences_server.api.gateway import GatewayRule

ENTRY_POINT_GROUP = "sixsentences.extensions"


class ExtensionError(RuntimeError):
    """An enabled extension is missing, invalid, or conflicts with the community or another one."""


@dataclass(frozen=True)
class RouterSpec:
    """Routes an extension adds to one deployable.

    ``deployable`` is a community deployable or one an enabled extension declares.
    ``build`` is called once for every application that serves the deployable and
    returns a new router, whose routes are mounted after the community routes.
    """

    deployable: str
    build: Callable[[AppContext], APIRouter]


@dataclass(frozen=True)
class Extension:
    """Everything one extension contributes; only ``name`` is required.

    ``name`` is the name it is registered and listed under. ``deployables`` run
    with ``SIX_SERVICE=<name>`` and serve health checks plus the routers mounted
    on them. ``gateway_rules`` follow the community rules, so they route only
    paths no community rule claims. ``cli`` returns command groups by name.
    ``models_module`` is imported when the extension loads, which adds its
    tables to the community metadata. ``migrations`` is the version directory
    of its Alembic branch.
    """

    name: str
    deployables: tuple[str, ...] = ()
    routers: tuple[RouterSpec, ...] = ()
    gateway_rules: tuple[GatewayRule, ...] = ()
    cli: Callable[[], Mapping[str, typer.Typer]] | None = None
    models_module: str | None = None
    migrations: Path | None = None


@lru_cache(maxsize=1)
def loaded() -> tuple[Extension, ...]:
    """Load the extensions named in ``SIX_EXTENSIONS``, in that order, or fail closed.

    Every consumer in a process shares the result, so factories run once.
    """
    names = _enabled_names(ExtensionSettings().extensions)
    if not names:
        return ()
    registered = _registered()
    return tuple(_load(name, registered.get(name, ())) for name in names)


def _enabled_names(setting: str) -> tuple[str, ...]:
    """Parse the comma-separated setting; a name listed twice is a mistake."""
    names = tuple(name.strip() for name in setting.split(",") if name.strip())
    repeated = sorted({name for name in names if names.count(name) > 1})
    if repeated:
        raise ExtensionError(f"SIX_EXTENSIONS lists {', '.join(repeated)} more than once")
    return names


def _registered() -> dict[str, tuple[EntryPoint, ...]]:
    """Every installed entry point of the extension group, by name."""
    found: dict[str, tuple[EntryPoint, ...]] = {}
    for entry in entry_points(group=ENTRY_POINT_GROUP):
        found[entry.name] = (*found.get(entry.name, ()), entry)
    return found


def _load(name: str, candidates: tuple[EntryPoint, ...]) -> Extension:
    """Create the extension registered as ``name`` and import its models."""
    if not candidates:
        raise ExtensionError(
            f"SIX_EXTENSIONS lists {name!r}, but no installed package registers it "
            f"in the {ENTRY_POINT_GROUP!r} entry point group"
        )
    if len(candidates) > 1:
        raise ExtensionError(
            f"extension {name!r} is registered by more than one installed package "
            f"({_packages(candidates)}); keep exactly one"
        )
    extension = _create(name, candidates[0])
    if extension.migrations is not None and not Path(extension.migrations).is_dir():
        raise ExtensionError(
            f"extension {name!r} names {extension.migrations} as its migrations, "
            "which is not a directory"
        )
    if extension.models_module is not None:
        _import_models(name, extension.models_module)
    return extension


def _create(name: str, entry: EntryPoint) -> Extension:
    """Call the registered factory and check that it describes ``name``."""
    try:
        extension = entry.load()()
    except ExtensionError:
        raise
    except Exception as exc:
        raise ExtensionError(f"extension {name!r} could not be loaded: {exc}") from exc
    if not isinstance(extension, Extension):
        raise ExtensionError(
            f"the factory of extension {name!r} returned {type(extension).__name__}, "
            "not an Extension"
        )
    if extension.name != name:
        raise ExtensionError(
            f"extension {name!r} calls itself {extension.name!r}; "
            "the registered and the declared name must match"
        )
    return extension


def _import_models(name: str, module: str) -> None:
    """Import the module that declares the tables of extension ``name``."""
    try:
        import_module(module)
    except Exception as exc:
        raise ExtensionError(
            f"the models of extension {name!r} ({module}) could not be imported: {exc}"
        ) from exc


def _packages(candidates: tuple[EntryPoint, ...]) -> str:
    """Name the distributions behind ``candidates`` for an error message."""
    return ", ".join(
        sorted(
            f"{entry.dist.name} {entry.dist.version}" if entry.dist else entry.value
            for entry in candidates
        )
    )
