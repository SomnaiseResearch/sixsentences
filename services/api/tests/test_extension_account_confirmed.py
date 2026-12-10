"""An extension adds its rows when a confirmation link confirms an address, in that transaction."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from extension_site import POINT_VARIANTS, SAMPLE, ExtensionSite
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from sixsentences_server import extensions
from sixsentences_server.api.app import create_app
from sixsentences_server.config import Settings
from sixsentences_server.core.auth import create_email_verification_token, provision_owner
from sixsentences_server.core.db import AuthToken, User, db_session, init_db
from sixsentences_server.extensions import ExtensionError

PASSWORD = "StrongPass123!"
REFUSED = {"detail": {"code": "login_refused", "message": "This account cannot sign in."}}


@pytest.fixture
def site(settings: Settings, extension_site: ExtensionSite) -> Iterator[ExtensionSite]:
    """The sample extension and the point variants, installed but not yet enabled."""
    del settings
    extension_site.install("sample-extension", SAMPLE)
    extension_site.install("point-variants", POINT_VARIANTS)
    yield extension_site


def _enable(site: ExtensionSite, *names: str) -> Any:
    """Enable ``names``, create every table and return the point variants module."""
    site.enable(*names)
    extensions.loaded()
    init_db()
    from sample_extension import point_variants

    return point_variants


def _unconfirmed(email: str) -> tuple[int, str]:
    """An owner whose address is not confirmed yet, with a fresh confirmation link."""
    with db_session() as session:
        user = provision_owner(session, email, PASSWORD, f"Lab {email}", email_verified=False)
        raw = create_email_verification_token(session, user)
        assert raw is not None
        return user.id, raw


def _confirm(raw: str) -> Any:
    return TestClient(create_app(), raise_server_exceptions=False).post(
        "/auth/verify", json={"token": raw}
    )


def _notes() -> list[str]:
    from sample_extension.models import notes

    with db_session() as session:
        return list(session.scalars(select(notes.c.body).order_by(notes.c.id)))


def _state(user_id: int) -> tuple[bool, int, int]:
    """Whether the address is confirmed, the unspent links and the sessions of the account."""
    with db_session() as session:
        user = session.get(User, user_id)
        assert user is not None
        links = session.scalar(
            select(func.count()).where(
                AuthToken.user_id == user_id,
                AuthToken.kind == "email_verification",
                AuthToken.revoked_at.is_(None),
            )
        )
        sessions = session.scalar(
            select(func.count()).where(AuthToken.user_id == user_id, AuthToken.kind == "session")
        )
        return user.email_verified_at is not None, int(links or 0), int(sessions or 0)


def test_a_confirmation_link_reaches_the_hook_once_the_address_is_confirmed(
    site: ExtensionSite,
) -> None:
    variants = _enable(site, "recording_confirmation")
    user_id, raw = _unconfirmed("ada@example.org")

    confirmed = _confirm(raw)
    again = _confirm(raw)

    assert confirmed.status_code == 200, confirmed.text
    assert set(confirmed.json()) == {"token", "email", "org_id"}
    assert again.status_code == 400
    assert variants.CONFIRMED == [("ada@example.org", True)]
    assert _notes() == [f"confirmed {user_id}"]
    assert _state(user_id) == (True, 0, 1)


def test_a_signup_that_needs_confirmation_reaches_the_hook_only_when_confirmed(
    site: ExtensionSite, settings: Settings
) -> None:
    variants = _enable(site, "recording_confirmation")
    settings.require_email_verification = True
    client = TestClient(create_app())

    registered = client.post(
        "/auth/register",
        json={"email": "lin@example.org", "password": PASSWORD, "name": "Lin", "org_name": "Lab"},
    )
    assert registered.status_code == 201, registered.text
    assert variants.CONFIRMED == []
    with db_session() as session:
        user = session.scalar(select(User).where(User.email == "lin@example.org"))
        assert user is not None
        raw = create_email_verification_token(session, user)
        assert raw is not None

    assert _confirm(raw).status_code == 200
    assert variants.CONFIRMED == [("lin@example.org", True)]


def test_accounts_created_with_a_confirmed_address_never_reach_the_hook(
    site: ExtensionSite,
) -> None:
    variants = _enable(site, "recording_confirmation")
    client = TestClient(create_app())

    registered = client.post(
        "/auth/register",
        json={"email": "ada@example.org", "password": PASSWORD, "name": "Ada", "org_name": "Lab"},
    )
    login = client.post("/auth/login", json={"email": "ada@example.org", "password": PASSWORD})

    assert registered.status_code == 201 and login.status_code == 200
    assert variants.CONFIRMED == []


def test_an_unknown_or_refused_link_never_reaches_the_hook(site: ExtensionSite) -> None:
    variants = _enable(site, "recording_confirmation", "closing_login")
    refused_id, refused = _unconfirmed("closed@example.org")

    unknown = _confirm("u" * 43)
    closed = _confirm(refused)

    assert unknown.status_code == 400
    assert (closed.status_code, closed.json()) == (403, REFUSED)
    assert variants.CONFIRMED == []
    assert _notes() == []
    assert _state(refused_id) == (False, 1, 0)


def test_a_hook_that_fails_leaves_the_address_unconfirmed_and_the_link_unspent(
    site: ExtensionSite,
) -> None:
    _enable(site, "failing_confirmation")
    user_id, raw = _unconfirmed("ada@example.org")

    failed = _confirm(raw)

    assert failed.status_code == 500
    assert _state(user_id) == (False, 1, 0)
    site.enable()
    assert _confirm(raw).status_code == 200
    assert _state(user_id) == (True, 0, 1)


def test_a_hook_that_answers_a_value_stops_the_confirmation(site: ExtensionSite) -> None:
    _enable(site, "returning_confirmation")
    user_id, raw = _unconfirmed("ada@example.org")

    with pytest.raises(ExtensionError, match="returned str from account_confirmed"):
        TestClient(create_app()).post("/auth/verify", json={"token": raw})

    assert _state(user_id) == (False, 1, 0)


def test_the_sample_welcomes_a_confirmed_account_in_its_workspace(site: ExtensionSite) -> None:
    site.enable("sample")
    extensions.loaded()
    init_db()
    user_id, raw = _unconfirmed("ada@example.org")

    confirmed = _confirm(raw)

    assert confirmed.status_code == 200, confirmed.text
    assert _notes() == [f"welcome account {user_id}"]


def test_an_async_hook_stops_loading(site: ExtensionSite) -> None:
    site.enable("async_confirmation")

    with pytest.raises(ExtensionError, match="sets account_confirmed to an async or generator"):
        extensions.loaded()
