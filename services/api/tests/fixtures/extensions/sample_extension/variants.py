"""More extensions for the loading tests: one that is valid and adds nothing, two that
repeat what the sample extension adds, and several that each break one rule.
"""

from collections.abc import Callable
from pathlib import Path

import typer
from fastapi import APIRouter

from sixsentences_server.extension_api import AppContext, Extension, GatewayRule, RouterSpec

from .commands import command_groups
from .routes import build_notes_router


def quiet() -> Extension:
    """A valid extension that contributes nothing."""
    return Extension(name="quiet")


def _router(method: str, path: str) -> Callable[[AppContext], APIRouter]:
    """A router factory with one route that answers ``method path``."""

    def build(ctx: AppContext) -> APIRouter:
        router = APIRouter(dependency_overrides_provider=ctx.app)
        router.add_api_route(path, lambda: {"answered": "by an extension"}, methods=[method])
        return router

    return build


def duplicate_operation() -> Extension:
    """Adds GET /auth/me, which the community already serves."""
    return Extension(
        name="duplicate_operation", routers=(RouterSpec("identity", _router("GET", "/auth/me")),)
    )


def renamed_parameter() -> Extension:
    """Adds GET /runs/{id}, the community's GET /runs/{run_id} under another name."""
    return Extension(
        name="renamed_parameter", routers=(RouterSpec("research", _router("GET", "/runs/{id}")),)
    )


def shadowed_path() -> Extension:
    """Adds GET /runs/sample-summary, which GET /runs/{run_id} answers first."""
    return Extension(
        name="shadowed_path",
        routers=(RouterSpec("research", _router("GET", "/runs/sample-summary")),),
    )


def unrouted() -> Extension:
    """Mounts a route that no gateway rule sends to its deployable."""
    return Extension(
        name="unrouted",
        deployables=("unrouted",),
        routers=(RouterSpec("unrouted", _router("GET", "/unrouted-status")),),
    )


def internal_router() -> Extension:
    """Mounts a route for calls between deployables, which no gateway rule matches."""
    return Extension(
        name="internal_router",
        deployables=("internal-router",),
        routers=(
            RouterSpec("internal-router", _router("GET", "/internal/router-status"), internal=True),
        ),
    )


def routed_internal_router() -> Extension:
    """Mounts an internal route whose path its own gateway rule claims."""
    return Extension(
        name="routed_internal_router",
        deployables=("routed-internal",),
        routers=(
            RouterSpec("routed-internal", _router("GET", "/routed-internal/status"), internal=True),
        ),
        gateway_rules=(
            GatewayRule("routed_internal", r"^/routed-internal(/|$)", "routed-internal"),
        ),
    )


def misrouted() -> Extension:
    """Mounts a route whose path the community research rule claims."""
    return Extension(
        name="misrouted",
        deployables=("misrouted",),
        routers=(RouterSpec("misrouted", _router("GET", "/projects/{project_id}/board")),),
        gateway_rules=(GatewayRule("misrouted", r"^/projects/[^/]+/board$", "misrouted"),),
    )


def unknown_deployable() -> Extension:
    """Mounts a router on a deployable that nothing declares."""
    return Extension(
        name="unknown_deployable",
        routers=(RouterSpec("nowhere", _router("GET", "/nowhere/status")),),
    )


def misnamed() -> Extension:
    """Is registered as ``misnamed`` but calls itself something else."""
    return Extension(name="somebody_else")


def not_an_extension() -> dict[str, str]:
    """Returns something that is not an Extension."""
    return {"name": "not_an_extension"}


def community_deployable() -> Extension:
    """Declares a deployable the community already runs."""
    return Extension(name="community_deployable", deployables=("identity",))


def command_clash() -> Extension:
    """Adds a command group with the name of a community command."""
    return Extension(name="command_clash", cli=lambda: {"db": typer.Typer()})


def rule_clash() -> Extension:
    """Adds a gateway rule with the name of a community rule."""
    return Extension(
        name="rule_clash", gateway_rules=(GatewayRule("identity", r"^/elsewhere$", "identity"),)
    )


def unportable_rule() -> Extension:
    """Uses a lookahead, which Caddy's RE2 matcher does not support."""
    return Extension(
        name="unportable_rule",
        gateway_rules=(GatewayRule("unportable", r"^/sample(?=/)", "identity"),),
    )


def failing_commands() -> Extension:
    """Has a command factory that raises."""

    def groups() -> dict[str, typer.Typer]:
        raise RuntimeError("the command module is broken")

    return Extension(name="failing_commands", cli=groups)


def listed_commands() -> Extension:
    """Has a command factory that returns a list instead of groups by name."""
    return Extension(name="listed_commands", cli=lambda: [typer.Typer()])


def stray_rule() -> Extension:
    """Sends a path to a deployable that nothing declares."""
    return Extension(
        name="stray_rule", gateway_rules=(GatewayRule("stray", r"^/stray$", "nowhere"),)
    )


def echo_routes() -> Extension:
    """Mounts the sample notes router on the sample deployable a second time."""
    return Extension(name="echo_routes", routers=(RouterSpec("sample", build_notes_router),))


def echo_commands() -> Extension:
    """Adds the ``sample`` command group a second time."""
    return Extension(name="echo_commands", cli=command_groups)


def missing_migrations() -> Extension:
    """Names a migrations directory that does not exist."""
    return Extension(
        name="missing_migrations", migrations=Path(__file__).resolve().parent / "no-such-directory"
    )


def missing_models() -> Extension:
    """Names a models module that does not exist."""
    return Extension(name="missing_models", models_module="sample_extension.no_such_models")


def schema_tables() -> Extension:
    """Keeps its one table in a schema of its own."""
    return Extension(name="schema_tables", models_module="sample_extension.schema_models")
