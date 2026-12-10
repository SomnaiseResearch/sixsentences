"""Extensions open operations of their own to API keys that hold a community scope."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from extension_site import POINT_VARIANTS, SAMPLE, ExtensionSite
from fastapi.testclient import TestClient

from sixsentences_server import extensions
from sixsentences_server.api.app import create_app
from sixsentences_server.api.services import create_deployable_app
from sixsentences_server.config import Settings
from sixsentences_server.core.auth import (
    _API_KEY_ROUTE_SCOPES,
    api_key_scope_for,
    public_api_route_scopes,
)
from sixsentences_server.extensions import ExtensionError
from sixsentences_server.extensions import api_key_scopes as extension_scopes

PASSWORD = "StrongPass123!"
REPORT = "/auth/sample-report"


@pytest.fixture
def site(settings: Settings, extension_site: ExtensionSite) -> Iterator[ExtensionSite]:
    """The sample extension and the point variants, installed but not yet enabled."""
    del settings
    extension_site.install("sample-extension", SAMPLE)
    extension_site.install("point-variants", POINT_VARIANTS)
    yield extension_site


def _owner(client: TestClient) -> None:
    created = client.post(
        "/auth/register",
        json={"email": "ada@example.org", "password": PASSWORD, "name": "Ada", "org_name": "Lab"},
    )
    assert created.status_code == 201, created.text
    client.headers["Authorization"] = f"Bearer {created.json()['token']}"


def _key(client: TestClient, *scopes: str) -> dict[str, str]:
    created = client.post("/auth/api-keys", json={"name": "script", "scopes": list(scopes)})
    assert created.status_code == 201, created.text
    return {"Authorization": f"Bearer {created.json()['api_key']}"}


def test_an_extension_operation_answers_keys_that_hold_its_scope(site: ExtensionSite) -> None:
    site.enable("sample")
    client = TestClient(create_app())
    _owner(client)
    assert client.post("/sample/notes", json={"body": "first"}).status_code == 201
    reader = _key(client, "research:read")
    librarian = _key(client, "library:read")
    machine = TestClient(create_app())

    read = machine.get("/sample/notes", headers=reader)
    unscoped = machine.get("/sample/notes", headers=librarian)
    write = machine.post("/sample/notes", headers=reader, json={"body": "second"})
    deployed = TestClient(create_deployable_app("sample")).get("/sample/notes", headers=reader)

    assert (read.status_code, read.json()) == (200, ["first"])
    assert unscoped.status_code == 403
    assert unscoped.json() == {
        "detail": {
            "code": "insufficient_scope",
            "message": "This endpoint requires the research:read scope.",
            "required_scope": "research:read",
            "granted_scopes": ["library:read"],
        }
    }
    assert write.status_code == 403
    assert write.json()["detail"]["code"] == "api_key_endpoint_forbidden"
    assert (deployed.status_code, deployed.json()) == (200, ["first"])
    assert api_key_scope_for("get", "/sample/notes") == "research:read"
    assert api_key_scope_for("POST", "/sample/notes") is None
    assert public_api_route_scopes() == {
        **_API_KEY_ROUTE_SCOPES,
        ("GET", "/sample/notes"): "research:read",
    }
    assert list(public_api_route_scopes())[-1] == ("GET", "/sample/notes")


def test_the_public_document_adds_the_extension_operations(site: ExtensionSite) -> None:
    site.enable()
    community = TestClient(create_app()).get("/public-api/openapi.json").json()
    site.enable("sample")

    document = TestClient(create_app()).get("/public-api/openapi.json").json()

    operation = document["paths"].pop("/sample/notes")
    assert list(operation) == ["get"]
    assert operation["get"]["x-required-scope"] == "research:read"
    assert operation["get"]["security"] == [{"ScopedApiKey": []}]
    assert set(operation["get"]["responses"]) >= {"200", "401", "403", "429"}
    assert document == community


def test_without_scopes_an_extension_operation_refuses_api_keys(site: ExtensionSite) -> None:
    site.enable("neutral_points")
    client = TestClient(create_app())
    _owner(client)
    key = _key(client, "research:read")

    session = client.get(REPORT)
    machine = TestClient(create_app()).get(REPORT, headers=key)
    document = client.get("/public-api/openapi.json").json()

    assert session.status_code == 200
    assert machine.status_code == 403
    assert machine.json()["detail"]["code"] == "api_key_endpoint_forbidden"
    assert REPORT not in document["paths"]
    assert public_api_route_scopes() == dict(_API_KEY_ROUTE_SCOPES)
    assert extension_scopes() == {}


def test_an_extension_opens_its_own_route_on_a_community_deployable(
    site: ExtensionSite,
) -> None:
    site.enable("scoped_route")
    client = TestClient(create_app())
    _owner(client)
    key = _key(client, "research:read")

    answered = TestClient(create_app()).get(REPORT, headers=key)

    assert answered.status_code == 200
    assert answered.json() == {"org_id": client.get("/auth/me").json()["org_id"]}


@pytest.mark.parametrize(
    ("names", "message"),
    [
        (("unknown_scope",), "opens GET /auth/sample-report to the scope 'notes:read', which"),
        (("delete_scope",), "opens DELETE /auth/sample-report to API keys; deleting stays"),
        (("malformed_scope",), "names 'GET /auth/sample-report' for an API key scope"),
        (("listed_scopes",), "lists its API key scopes as list, not a mapping"),
        (
            ("sample", "twice_scope"),
            "'twice_scope' opens GET /sample/notes to API keys, which extension 'sample'",
        ),
    ],
)
def test_a_scope_that_breaks_a_rule_stops_loading(
    site: ExtensionSite, names: tuple[str, ...], message: str
) -> None:
    site.enable(*names)

    with pytest.raises(ExtensionError, match=message):
        extensions.loaded()


@pytest.mark.parametrize(
    ("names", "message"),
    [
        (("community_scope",), "opens GET /runs to API keys, but that is a community operation"),
        (("session_scope",), "opens POST /auth/password to API keys, but that is a community"),
        (("unserved_scope",), "opens GET /auth/sample-report to API keys, but no route of"),
        (("sample", "foreign_scope"), "opens POST /sample/notes to API keys, but no route of"),
        (("misrouted_scope",), "'misrouted_scope' lists 'not a router' as a router"),
        (
            ("internal_scope",),
            "opens GET /internal/sample-report to API keys, but an internal router serves it",
        ),
    ],
)
def test_a_scope_for_an_operation_that_is_not_the_extensions_own_stops_startup(
    site: ExtensionSite, names: tuple[str, ...], message: str
) -> None:
    site.enable(*names)
    extensions.loaded()

    for build in (create_app, lambda: create_deployable_app("identity")):
        with pytest.raises(ExtensionError, match=message):
            build()
