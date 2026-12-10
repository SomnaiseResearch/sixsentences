"""An extension adds its rows when an account or workspace is created, in the same transaction."""

from __future__ import annotations

import io
import json
import zipfile
from collections.abc import Iterator
from typing import Any

import pytest
from api_seams import patch_api
from extension_site import POINT_VARIANTS, SAMPLE, ExtensionSite
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from typer.testing import CliRunner

from sixsentences_server import extensions
from sixsentences_server.api.app import create_app
from sixsentences_server.cli import app as cli
from sixsentences_server.config import Settings
from sixsentences_server.core.db import Org, User, db_session
from sixsentences_server.core.google_auth import GoogleIdentity
from sixsentences_server.extensions import ExtensionError

PASSWORD = "StrongPass123!"
GOOGLE_CLIENT = "browser-client.apps.googleusercontent.com"


@pytest.fixture
def site(settings: Settings, extension_site: ExtensionSite) -> Iterator[ExtensionSite]:
    """The sample extension and the point variants, installed but not yet enabled."""
    del settings
    extension_site.install("sample-extension", SAMPLE)
    extension_site.install("point-variants", POINT_VARIANTS)
    yield extension_site


def _enable(site: ExtensionSite, name: str) -> Any:
    site.enable(name)
    extensions.loaded()
    from sample_extension import point_variants

    return point_variants


def _register(client: TestClient, email: str) -> Any:
    return client.post(
        "/auth/register",
        json={"email": email, "password": PASSWORD, "name": "Ada", "org_name": f"Lab {email}"},
    )


def _create_owner(email: str) -> Any:
    return CliRunner().invoke(
        cli,
        ["auth", "create-owner", "--email", email, "--org", f"Lab {email}"],
        input=f"{PASSWORD}\n{PASSWORD}\n",
    )


def _google(client: TestClient, monkeypatch: pytest.MonkeyPatch, settings: Settings) -> Any:
    settings.google_oauth_client_id = GOOGLE_CLIENT
    identity = GoogleIdentity(
        subject="google-sub-1", email="grace@gmail.com", email_verified=True, given_name="Grace"
    )
    patch_api(monkeypatch, "verify_google_id_token", lambda credential, client_id: identity)
    return client.post("/auth/google", json={"credential": "g" * 120, "intent": "signup"})


def _counts() -> tuple[int, int]:
    with db_session() as session:
        return (
            int(session.scalar(select(func.count()).select_from(Org)) or 0),
            int(session.scalar(select(func.count()).select_from(User)) or 0),
        )


def _notes() -> list[str]:
    from sample_extension.models import notes

    with db_session() as session:
        return list(session.scalars(select(notes.c.body).order_by(notes.c.id)))


def test_every_way_an_account_is_created_reaches_the_hook(
    site: ExtensionSite, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    variants = _enable(site, "recording_creation")
    client = TestClient(create_app())

    assert _register(client, "ada@example.org").status_code == 201
    settings.require_email_verification = True
    assert _register(client, "lin@example.org").status_code == 201
    settings.require_email_verification = False
    assert _google(client, monkeypatch, settings).status_code == 200
    assert _create_owner("cli@example.org").exit_code == 0
    owner = TestClient(create_app())
    owner.headers["Authorization"] = (
        "Bearer "
        + owner.post("/auth/login", json={"email": "ada@example.org", "password": PASSWORD}).json()[
            "token"
        ]
    )
    member = owner.post(
        "/orgs/current/users", json={"email": "member@example.org", "password": PASSWORD}
    )

    assert member.status_code == 201, member.text
    assert variants.CREATED == [
        ("ada@example.org", "owner", "signup"),
        ("lin@example.org", "owner", "signup"),
        ("grace@gmail.com", "owner", "google"),
        ("cli@example.org", "owner", "command"),
        ("member@example.org", "member", "member"),
    ]
    assert _notes() == [
        "created ada@example.org by signup",
        "created lin@example.org by signup",
        "created grace@gmail.com by google",
        "created cli@example.org by command",
        "created member@example.org by member",
    ]


def test_the_first_account_of_a_local_workspace_reaches_the_hook(
    site: ExtensionSite, settings: Settings
) -> None:
    variants = _enable(site, "recording_creation")
    settings.deployment_mode = "local"

    created = TestClient(create_app()).post(
        "/auth/setup",
        json={"email": "first@example.org", "password": PASSWORD, "name": "Ada"},
    )

    assert created.status_code == 201, created.text
    assert variants.CREATED == [("first@example.org", "owner", "setup")]


def test_a_hook_that_fails_rolls_every_creation_back(
    site: ExtensionSite, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    _enable(site, "failing_creation")
    client = TestClient(create_app(), raise_server_exceptions=False)

    signup = _register(client, "ada@example.org")
    google = _google(client, monkeypatch, settings)
    command = _create_owner("cli@example.org")
    settings.deployment_mode = "local"
    setup = client.post(
        "/auth/setup", json={"email": "first@example.org", "password": PASSWORD, "name": "Ada"}
    )

    assert (signup.status_code, google.status_code, setup.status_code) == (500, 500, 500)
    assert command.exit_code == 1
    assert "error: extension 'failing_creation' could not take part in creating" in command.output
    assert _counts() == (0, 0)


def test_a_failing_hook_keeps_a_member_from_being_added(site: ExtensionSite) -> None:
    client = TestClient(create_app(), raise_server_exceptions=False)
    created = _register(client, "ada@example.org")
    client.headers["Authorization"] = f"Bearer {created.json()['token']}"
    _enable(site, "failing_creation")

    member = client.post(
        "/orgs/current/users", json={"email": "member@example.org", "password": PASSWORD}
    )

    assert member.status_code == 500
    assert _counts() == (1, 1)


def test_a_hook_that_answers_a_value_stops_the_creation(site: ExtensionSite) -> None:
    _enable(site, "returning_creation")

    with pytest.raises(ExtensionError, match="returned str from account_created"):
        _register(TestClient(create_app()), "ada@example.org")

    assert _counts() == (0, 0)


def test_the_sample_keeps_an_account_row_it_exports_and_erases(site: ExtensionSite) -> None:
    site.enable("sample")
    extensions.loaded()
    from sample_extension.models import accounts

    client = TestClient(create_app())
    created = _register(client, "ada@example.org")
    client.headers["Authorization"] = f"Bearer {created.json()['token']}"
    user_id = created.json()["user"]["id"]

    exported = client.post("/auth/account/export", json={"password": PASSWORD})
    archive = zipfile.ZipFile(io.BytesIO(exported.content))
    deleted = client.request("DELETE", "/auth/account", json={"password": PASSWORD})

    rows = json.loads(archive.read("data/sample_accounts.json"))
    assert [(row["user_id"], row["origin"], row["expires_at"]) for row in rows] == [
        (user_id, "signup", None)
    ]
    assert deleted.status_code == 200, deleted.text
    with db_session() as session:
        assert session.scalar(select(func.count()).select_from(accounts)) == 0


def test_an_async_hook_stops_loading(site: ExtensionSite) -> None:
    site.enable("async_creation")

    with pytest.raises(ExtensionError, match="sets account_created to an async or generator"):
        extensions.loaded()
