"""Extension routers join the deployable they name, after the community routes."""

from __future__ import annotations

import pytest
from extension_site import SAMPLE, VARIANTS, ExtensionSite
from fastapi import FastAPI
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from starlette.routing import WebSocketRoute

from sixsentences_server.api import services
from sixsentences_server.api.app import create_app
from sixsentences_server.api.gateway import DEPLOYABLES, all_deployables, deployable_for
from sixsentences_server.api.services import create_deployable_app
from sixsentences_server.extensions import ExtensionError

SAMPLE_ROUTES = {
    ("GET", "/sample/notes"),
    ("POST", "/sample/notes"),
    ("POST", "/sample/contacts"),
}
GREETING = ("GET", "/auth/sample-greeting")
HEALTH = {("GET", "/health"), ("GET", "/health/ready")}


def _table(app: FastAPI) -> list[tuple[str, str, str]]:
    """Every route in order, as method set, path and endpoint."""
    table = []
    for route in app.routes:
        methods = "WS" if isinstance(route, WebSocketRoute) else ",".join(sorted(route.methods))
        endpoint = route.endpoint
        table.append((methods, route.path, f"{endpoint.__module__}.{endpoint.__qualname__}"))
    return table


def _operations(app: FastAPI) -> set[tuple[str, str]]:
    found: set[tuple[str, str]] = set()
    for route in app.routes:
        if isinstance(route, WebSocketRoute):
            found.add(("WS", route.path))
        for method in getattr(route, "methods", None) or ():
            found.add((method, route.path))
    return found


def _community(name: str) -> FastAPI:
    """The deployable assembled from community route factories only."""
    bare = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    return services._assemble(bare, DEPLOYABLES[name])


@pytest.fixture
def sample(settings: object, extension_site: ExtensionSite) -> ExtensionSite:
    del settings
    extension_site.install("sample-extension", SAMPLE)
    extension_site.enable("sample")
    return extension_site


@pytest.mark.parametrize("name", sorted(DEPLOYABLES))
def test_without_extensions_a_deployable_serves_its_community_routes_unchanged(
    settings: object, extension_site: ExtensionSite, name: str
) -> None:
    del settings
    extension_site.enable()

    assert _table(create_deployable_app(name)) == _table(_community(name))


def test_extension_routes_are_served_only_by_the_deployable_they_name(sample: object) -> None:
    del sample
    served = {name: _operations(create_deployable_app(name)) for name in all_deployables()}

    assert set(served) == {*DEPLOYABLES, "sample"}
    assert served["sample"] == HEALTH | SAMPLE_ROUTES
    assert GREETING in served["identity"]
    for name, operations in served.items():
        if name != "sample":
            assert not operations & SAMPLE_ROUTES, name
        if name != "identity":
            assert GREETING not in operations, name


def test_extension_routes_follow_the_community_routes(sample: object) -> None:
    del sample
    identity = _table(create_deployable_app("identity"))
    community = _table(_community("identity"))

    assert identity[: len(community)] == community
    assert [(methods, path) for methods, path, _ in identity[len(community) :]] == [
        ("GET", "/auth/sample-greeting")
    ]


def test_the_all_in_one_app_serves_extension_routes_with_community_sessions(
    sample: object,
) -> None:
    del sample
    client = TestClient(create_app())
    assert client.get("/sample/notes").status_code == 401

    registered = client.post(
        "/auth/register",
        json={
            "email": "owner@example.org",
            "password": "StrongPass123!",
            "org_name": "Acme",
            "name": "Owner",
        },
    )
    assert registered.status_code == 201, registered.text
    client.headers["Authorization"] = f"Bearer {registered.json()['token']}"

    assert client.post("/sample/notes", json={"body": "first"}).status_code == 201
    assert client.get("/sample/notes").json() == ["first"]
    assert client.get("/auth/sample-greeting").json() == {
        "greeting": "hello from the sample extension"
    }

    deployable = TestClient(create_deployable_app("sample"))
    deployable.headers["Authorization"] = client.headers["Authorization"]
    assert deployable.get("/health").status_code == 200
    assert deployable.get("/sample/notes").json() == ["first"]
    assert deployable.get("/auth/me").status_code == 404


def test_an_extension_deployable_exists_only_while_its_extension_is_enabled(
    settings: object, extension_site: ExtensionSite
) -> None:
    del settings
    extension_site.install("sample-extension", SAMPLE)
    extension_site.enable()

    with pytest.raises(ValueError, match="unknown deployable: sample"):
        create_deployable_app("sample")


@pytest.mark.parametrize(
    ("variant", "deployable", "message"),
    [
        (
            "duplicate_operation",
            "identity",
            "adds GET /auth/me, but the community already answers it with GET /auth/me",
        ),
        (
            "renamed_parameter",
            "research",
            r"adds GET /runs/\{id\}, but the community already answers it "
            r"with GET /runs/\{run_id\}",
        ),
        (
            "shadowed_path",
            "research",
            r"adds GET /runs/sample-summary, but the community already answers it "
            r"with GET /runs/\{run_id\}",
        ),
    ],
)
def test_a_route_the_community_already_answers_stops_startup(
    settings: object, extension_site: ExtensionSite, variant: str, deployable: str, message: str
) -> None:
    del settings
    extension_site.install("sample-variants", VARIANTS)
    extension_site.enable(variant)

    with pytest.raises(ExtensionError, match=message):
        create_deployable_app(deployable)
    with pytest.raises(ExtensionError, match=message):
        create_app()


def test_a_route_another_extension_already_answers_stops_startup(
    settings: object, extension_site: ExtensionSite
) -> None:
    del settings
    extension_site.install("sample-extension", SAMPLE)
    extension_site.install("sample-variants", VARIANTS)
    extension_site.enable("sample", "echo_routes")

    for start in (lambda: create_deployable_app("sample"), create_app):
        with pytest.raises(
            ExtensionError,
            match="'echo_routes' adds GET /sample/notes, but extension 'sample' already answers",
        ):
            start()


@pytest.mark.parametrize(
    ("community", "extension"),
    [
        ("/items/{item_id:int}", "/items/{name}"),
        ("/items/{item_id}", "/items/{number:int}"),
        ("/files/{folder}/{name}", "/files/{rest:path}"),
    ],
)
def test_the_route_check_finds_overlaps_through_typed_parameters(
    community: str, extension: str
) -> None:
    taken = [("the community", APIRoute(community, lambda: None, methods=["GET"]))]
    route = APIRoute(extension, lambda: None, methods=["GET"])

    with pytest.raises(ExtensionError, match="but the community already answers it"):
        services._check_unanswered("probe", route, taken)


@pytest.mark.parametrize(
    ("variant", "message"),
    [
        ("unrouted", "mounts GET /unrouted-status on 'unrouted', but no gateway rule matches it"),
        (
            "misrouted",
            r"mounts GET /projects/\{project_id\}/board on 'misrouted', "
            "but the gateway sends it to 'research'",
        ),
    ],
)
def test_a_route_the_gateway_sends_elsewhere_stops_startup(
    settings: object, extension_site: ExtensionSite, variant: str, message: str
) -> None:
    del settings
    extension_site.install("sample-variants", VARIANTS)
    extension_site.enable(variant)

    for start in (lambda: create_deployable_app(variant), create_app):
        with pytest.raises(ExtensionError, match=message):
            start()


def test_an_internal_router_is_served_only_where_no_gateway_rule_reaches_it(
    settings: object, extension_site: ExtensionSite
) -> None:
    del settings
    extension_site.install("sample-variants", VARIANTS)
    extension_site.enable("internal_router")
    internal = ("GET", "/internal/router-status")

    served = {name: _operations(create_deployable_app(name)) for name in all_deployables()}

    assert served["internal-router"] == HEALTH | {internal}
    assert all(internal not in served[name] for name in DEPLOYABLES)
    assert deployable_for(*internal) is None
    for app in (create_deployable_app("internal-router"), create_app()):
        assert TestClient(app).get(internal[1]).json() == {"answered": "by an extension"}


def test_an_internal_route_the_gateway_sends_somewhere_stops_startup(
    settings: object, extension_site: ExtensionSite
) -> None:
    del settings
    extension_site.install("sample-variants", VARIANTS)
    extension_site.enable("routed_internal_router")
    message = (
        "mounts the internal route GET /routed-internal/status on 'routed-internal', "
        "but the gateway sends it to 'routed-internal'"
    )

    for start in (lambda: create_deployable_app("routed-internal"), create_app):
        with pytest.raises(ExtensionError, match=message):
            start()


@pytest.mark.parametrize("deployable", ["platform", "identity", "all"])
def test_a_router_for_an_unknown_deployable_stops_every_deployable(
    settings: object, extension_site: ExtensionSite, deployable: str
) -> None:
    del settings
    extension_site.install("sample-variants", VARIANTS)
    extension_site.enable("unknown_deployable")

    with pytest.raises(ExtensionError, match="router on the unknown deployable 'nowhere'"):
        create_deployable_app(deployable)


def test_an_extension_cannot_declare_a_community_deployable(
    settings: object, extension_site: ExtensionSite
) -> None:
    del settings
    extension_site.install("sample-variants", VARIANTS)
    extension_site.enable("community_deployable")

    with pytest.raises(ExtensionError, match="'identity', which the community already declares"):
        create_deployable_app("identity")
