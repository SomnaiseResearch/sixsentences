"""Service registry: which route factories make up each deployable service.

Enabled extensions add routers to deployables (``sixsentences_server.extensions``).
Their routes are mounted after the community routes of the same application.
"""

import re
from collections.abc import Callable, Sequence
from functools import lru_cache
from typing import Any

from fastapi import APIRouter, FastAPI
from starlette.routing import BaseRoute, Match, Route, WebSocketRoute

import sixsentences_server
from sixsentences_server import extensions
from sixsentences_server.api import (
    assistant,
    datahub,
    identity,
    library,
    platform,
    review,
    studies,
    writing,
)
from sixsentences_server.api.context import AppContext, build_context
from sixsentences_server.api.gateway import all_deployables, all_rules, deployable_for
from sixsentences_server.api.http import create_base_app
from sixsentences_server.core.legal import legal_versions
from sixsentences_server.extensions import ExtensionError, RouterSpec

RouterFactory = Callable[[AppContext], APIRouter]
Installer = Callable[[FastAPI], None]
ExtensionRouter = tuple[str, RouterSpec]
Operation = tuple[str, str]

_PATH_PARAMETER = re.compile(r"\{[^{}:]+(?::([^{}]+))?\}")
_PROBE_WORDS = ("probe", "1")
_UUID_PROBE = "00000000-0000-0000-0000-000000000000"

SERVICES: dict[str, tuple[Sequence[RouterFactory], Sequence[Installer]]] = {
    "identity": (identity.ROUTERS, identity.INSTALLERS),
    "library": (library.ROUTERS, library.INSTALLERS),
    "review": (review.ROUTERS, review.INSTALLERS),
    "assistant": (assistant.ROUTERS, assistant.INSTALLERS),
    "writing": (writing.ROUTERS, writing.INSTALLERS),
    "datahub": (datahub.ROUTERS, datahub.INSTALLERS),
    "studies": (studies.ROUTERS, studies.INSTALLERS),
    "platform": (platform.ROUTERS, platform.INSTALLERS),
}

# Route registration order of the original single application. Overlapping
# paths resolve to the first match, so the all-in-one app keeps this order.
ALL_IN_ONE_ORDER: tuple[RouterFactory, ...] = (
    platform.health.build_router,
    assistant.agent_turns.build_router,
    identity.sessions.build_router,
    identity.account.build_router,
    identity.two_factor.build_router,
    identity.devices.build_router,
    library.capture.build_router,
    identity.api_keys.build_router,
    platform.privacy.build_router,
    identity.members.build_router,
    assistant.models.build_router,
    review.runs.build_router,
    platform.usage.build_router,
    writing.templates.build_router,
    writing.documents.build_router,
    writing.edits.build_router,
    writing.collaboration.build_router,
    writing.sources.build_router,
    writing.compile.build_router,
    writing.public.build_router,
    writing.chat.build_router,
    datahub.analyses.build_router,
    studies.surveys.build_router,
    studies.public.build_router,
    datahub.datasets.build_router,
    datahub.repository_connections.build_router,
    datahub.repository_analyses.build_router,
    datahub.figures.build_router,
    studies.interviews.build_router,
    studies.voice.build_router,
    studies.voice_chat.build_router,
    library.imports.build_router,
    library.references.build_router,
    identity.webhooks.build_router,
    identity.projects.build_router,
    review.projects.build_router,
    review.evidence.build_router,
    review.control_room.build_router,
    review.protocol.build_router,
    review.screening.build_router,
    library.documents.build_router,
    library.run_documents.build_router,
    library.shares.build_router,
    library.citations.build_router,
    library.enrichments.build_router,
    library.annotations.build_router,
    library.translations.build_router,
    review.exports.build_router,
    library.web_sources.build_router,
    review.public.build_router,
    assistant.chat.build_router,
    assistant.companion.build_router,
    review.extraction.build_router,
    review.living.build_router,
    platform.openapi.build_router,
    assistant.mcp.build_router,
)


def create_service_app(name: str) -> FastAPI:
    """Create the application for one service package, or for all of them with ``"all"``.

    ``"all"`` also serves the routers of every enabled extension.
    """
    if name == "all":
        routers = _extension_routers(None)
        return _assemble(create_base_app(), tuple(SERVICES), routers)
    if name not in SERVICES:
        raise ValueError(f"unknown service: {name}")
    return _assemble(create_base_app(), (name,))


def create_deployable_app(name: str) -> FastAPI:
    """Create the application of one deployable from ``api/gateway.py``, or ``"all"``.

    Enabled extensions can declare deployables and mount routers on any deployable.
    """
    if name == "all":
        return create_service_app("all")
    deployables = all_deployables()
    if name not in deployables:
        raise ValueError(f"unknown deployable: {name}")
    routers = _extension_routers(name)
    return _assemble(create_base_app(), deployables[name], routers)


@lru_cache(maxsize=1)
def contract_app() -> FastAPI:
    """Every route API keys may reach on a bare application, for documents that describe the API.

    A deployable serves only part of the API, but the public OpenAPI document it
    publishes must still cover every operation. Beside the community routes it
    holds the routes of enabled extensions that open operations to API keys;
    ``app.state.extension_operations`` names the extension behind each of their
    operations and ``app.state.internal_operations`` holds those of internal routers.
    """
    app = FastAPI(
        title="SixSentences_ API",
        version=sixsentences_server.__version__,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    routers = tuple(
        (extension.name, spec)
        for extension in extensions.loaded()
        if extension.api_key_scopes
        for spec in extension.routers
    )
    operations: dict[Operation, str] = {}
    internal: set[Operation] = set()
    app = _assemble(app, tuple(SERVICES), routers, operations, internal)
    app.state.extension_operations = operations
    app.state.internal_operations = frozenset(internal)
    return app


def _assemble(
    app: FastAPI,
    services: Sequence[str],
    routers: Sequence[ExtensionRouter] = (),
    operations: dict[Operation, str] | None = None,
    internal: set[Operation] | None = None,
) -> FastAPI:
    ctx = build_context(app)
    selected = set(services)
    factories = [f for f in ALL_IN_ONE_ORDER if f.__module__.split(".")[2] in selected]
    if platform.health.build_router not in factories:
        # Every deployable answers its own health checks.
        factories.insert(0, platform.health.build_router)
    for factory in factories:
        # Flat routes, as the route installers attach theirs: route-level checks
        # and the contract tooling read app.routes directly.
        app.router.routes.extend(factory(ctx).routes)
    for service in SERVICES:
        if service in selected:
            for install in SERVICES[service][1]:
                install(app)
    if routers:
        app.router.routes.extend(_extension_routes(ctx, routers, operations, internal))
    return app


def _extension_routers(deployable: str | None) -> tuple[ExtensionRouter, ...]:
    """The routers enabled extensions mount on ``deployable``, or on any for ``None``.

    Every extension router and gateway rule is checked, not only the selected
    ones, so a contribution that no deployable or gateway could use stops each
    process instead of going missing. So are the legal gate exemptions, the
    legal documents and the API key scopes an extension provides.
    """
    all_rules()
    _check_legal_gate_exemptions()
    _check_legal_documents()
    known = all_deployables()
    selected: list[ExtensionRouter] = []
    for extension in extensions.loaded():
        for spec in extension.routers:
            if not isinstance(spec, RouterSpec):
                raise ExtensionError(f"extension {extension.name!r} lists {spec!r} as a router")
            if spec.deployable not in known:
                raise ExtensionError(
                    f"extension {extension.name!r} mounts a router on the unknown "
                    f"deployable {spec.deployable!r}"
                )
            if deployable is None or spec.deployable == deployable:
                selected.append((extension.name, spec))
    _check_api_key_scopes()
    return tuple(selected)


def _check_legal_gate_exemptions() -> None:
    """Fail if an extension exempts a community operation from the legal gate."""
    exempting = [extension for extension in extensions.loaded() if extension.legal_gate_exempt]
    if not exempting:
        return
    community = {
        (method, route.path)
        for route in _community_routes()
        if isinstance(route, Route)
        for method in route.methods or ()
    }
    for extension in exempting:
        for method, path in sorted(extension.legal_gate_exempt):
            if (method, path) in community:
                raise ExtensionError(
                    f"extension {extension.name!r} exempts {method} {path} from the legal "
                    "gate, but that is a community operation; an extension exempts only "
                    "its own routes"
                )


def _check_api_key_scopes() -> None:
    """Fail unless every operation an extension opens to API keys is a public route of its own.

    A community operation, session-only ones included, stays as the community
    made it; an operation no route of the extension answers could not be called,
    and one of an internal router is one the gateway never sends.
    """
    opened = [
        (extension.name, method, path)
        for extension in extensions.loaded()
        for method, path in extension.api_key_scopes
    ]
    if not opened:
        return
    community = _community_routes()
    for owner, method, path in opened:
        for probe in _probe_paths(path):
            scope = _probe_scope(method, probe)
            if any(route.matches(scope)[0] is Match.FULL for route in community):
                raise ExtensionError(
                    f"extension {owner!r} opens {method} {path} to API keys, but that is a "
                    "community operation; an extension opens only its own routes"
                )
    app = contract_app()
    served = app.state.extension_operations
    for owner, method, path in opened:
        if served.get((method, path)) != owner:
            raise ExtensionError(
                f"extension {owner!r} opens {method} {path} to API keys, but no route of "
                "that extension answers it"
            )
        if (method, path) in app.state.internal_operations:
            raise ExtensionError(
                f"extension {owner!r} opens {method} {path} to API keys, but an internal "
                "router serves it; API keys reach only routes the gateway sends"
            )


def _check_legal_documents() -> None:
    """Fail at startup if the legal documents of an extension cannot name their versions."""
    providers = [e.name for e in extensions.loaded() if e.legal_documents is not None]
    if not providers:
        return
    try:
        legal_versions()
    except Exception as exc:
        raise ExtensionError(
            f"the legal documents of extension {providers[0]!r} cannot name their versions: {exc}"
        ) from exc


def _extension_routes(
    ctx: AppContext,
    routers: Sequence[ExtensionRouter],
    operations: dict[Operation, str] | None = None,
    internal: set[Operation] | None = None,
) -> list[BaseRoute]:
    """Build extension routers and refuse a route that could not run.

    A route runs only if no route mounted before it answers its requests, the
    community routes of every deployable included, and if the gateway sends
    those requests to the deployable it is mounted on, or for an internal
    router nowhere. ``operations`` receives the extension behind each operation
    built and ``internal`` the operations of internal routers.
    """
    taken: list[tuple[str, BaseRoute]] = [("the community", route) for route in _community_routes()]
    built: list[BaseRoute] = []
    for owner, spec in routers:
        router = spec.build(ctx)
        if not isinstance(router, APIRouter):
            raise ExtensionError(f"a router factory of extension {owner!r} returned {router!r}")
        for route in router.routes:
            if not isinstance(route, (Route, WebSocketRoute)):
                raise ExtensionError(
                    f"extension {owner!r} mounts a {type(route).__name__}; "
                    "only HTTP and WebSocket routes are supported"
                )
            _check_unanswered(owner, route, taken)
            if spec.internal:
                _check_unrouted(owner, spec.deployable, route)
            else:
                _check_gateway(owner, spec.deployable, route)
            taken.append((f"extension {owner!r}", route))
            built.append(route)
            for method in _methods(route):
                if operations is not None:
                    operations[(method, route.path)] = owner
                if internal is not None and spec.internal:
                    internal.add((method, route.path))
    return built


@lru_cache(maxsize=1)
def _community_routes() -> tuple[BaseRoute, ...]:
    """Every community route of every deployable, to test extension routes against."""
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    return tuple(_assemble(app, tuple(SERVICES)).routes)


def _check_unanswered(
    owner: str, route: Route | WebSocketRoute, taken: Sequence[tuple[str, BaseRoute]]
) -> None:
    """Fail if a route mounted earlier answers requests meant for ``route``."""
    for method in _methods(route):
        for path in _probe_paths(route.path):
            scope = _probe_scope(method, path)
            for holder, other in taken:
                if other.matches(scope)[0] is Match.FULL:
                    raise ExtensionError(
                        f"extension {owner!r} adds {method} {route.path}, but {holder} "
                        f"already answers it with {method} {getattr(other, 'path', other)}"
                    )


def _check_gateway(owner: str, deployable: str, route: Route | WebSocketRoute) -> None:
    """Fail if the gateway would send requests for ``route`` to another deployable."""
    for method in _methods(route):
        for path in _probe_paths(route.path):
            target = deployable_for("GET" if method == "WS" else method, path)
            if target != deployable:
                reason = (
                    "no gateway rule matches it"
                    if target is None
                    else f"the gateway sends it to {target!r}"
                )
                raise ExtensionError(
                    f"extension {owner!r} mounts {method} {route.path} on {deployable!r}, "
                    f"but {reason}"
                )


def _check_unrouted(owner: str, deployable: str, route: Route | WebSocketRoute) -> None:
    """Fail if the gateway would send requests for the internal ``route`` anywhere."""
    for method in _methods(route):
        for path in _probe_paths(route.path):
            target = deployable_for("GET" if method == "WS" else method, path)
            if target is not None:
                raise ExtensionError(
                    f"extension {owner!r} mounts the internal route {method} {route.path} "
                    f"on {deployable!r}, but the gateway sends it to {target!r}"
                )


def _methods(route: Route | WebSocketRoute) -> tuple[str, ...]:
    """The methods of ``route``, with ``WS`` for a WebSocket."""
    if isinstance(route, WebSocketRoute):
        return ("WS",)
    return tuple(sorted(route.methods or ()))


def _probe_paths(path: str) -> tuple[str, ...]:
    """Concrete paths that ``path`` matches, with parameters as words and as numbers.

    A route that answers only one of the two, such as one with an ``int``
    parameter, still counts; a ``path`` parameter spans two segments.
    """
    return tuple(_concrete(path, word) for word in _PROBE_WORDS)


def _concrete(path: str, word: str) -> str:
    """Fill every parameter of ``path`` with a value its converter accepts."""

    def value(parameter: re.Match[str]) -> str:
        converter = parameter.group(1) or "str"
        if converter == "uuid":
            return _UUID_PROBE
        if converter in {"int", "float"}:
            return "1"
        return f"{word}/{word}" if converter == "path" else word

    return _PATH_PARAMETER.sub(value, path)


def _probe_scope(method: str, path: str) -> dict[str, Any]:
    """The request scope of ``method path``, to ask a route whether it answers."""
    if method == "WS":
        return {"type": "websocket", "path": path, "root_path": ""}
    return {"type": "http", "path": path, "root_path": "", "method": method}
