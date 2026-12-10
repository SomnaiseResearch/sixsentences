"""An extension refuses sign-ins it does not want, after the credentials are verified."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from api_seams import patch_api
from extension_site import POINT_VARIANTS, SAMPLE, ExtensionSite
from fastapi.testclient import TestClient
from sqlalchemy import func, select, update

from sixsentences_server import extensions
from sixsentences_server.api.app import create_app
from sixsentences_server.config import Settings
from sixsentences_server.core.auth import create_email_verification_token, provision_owner
from sixsentences_server.core.db import AuthToken, User, db_session, init_db
from sixsentences_server.core.google_auth import GoogleIdentity
from sixsentences_server.core.mfa import totp_code
from sixsentences_server.extensions import ExtensionError

PASSWORD = "StrongPass123!"
GOOGLE_CLIENT = "browser-client.apps.googleusercontent.com"
REFUSED = {"detail": {"code": "login_refused", "message": "This account cannot sign in."}}


@pytest.fixture
def site(settings: Settings, extension_site: ExtensionSite) -> Iterator[ExtensionSite]:
    """The sample extension and the point variants, installed but not yet enabled."""
    del settings
    extension_site.install("sample-extension", SAMPLE)
    extension_site.install("point-variants", POINT_VARIANTS)
    yield extension_site


def _enable(site: ExtensionSite, name: str) -> None:
    """Enable ``name`` and create every table."""
    site.enable(name)
    extensions.loaded()
    init_db()


def _account(email: str, *, verified: bool = True) -> int:
    with db_session() as session:
        return provision_owner(session, email, PASSWORD, f"Lab {email}", email_verified=verified).id


def _sessions(user_id: int) -> int:
    with db_session() as session:
        statement = select(func.count()).where(
            AuthToken.user_id == user_id, AuthToken.kind.in_(("session", "mfa_challenge"))
        )
        return int(session.scalar(statement) or 0)


def _login(email: str, password: str = PASSWORD) -> Any:
    return TestClient(create_app()).post("/auth/login", json={"email": email, "password": password})


def test_a_refused_account_gets_a_fixed_answer_and_no_session(site: ExtensionSite) -> None:
    _enable(site, "closing_login")
    refused_id = _account("closed@example.org")
    allowed_id = _account("open@example.org")

    refused = _login("closed@example.org")
    allowed = _login("open@example.org")

    assert (refused.status_code, refused.json()) == (403, REFUSED)
    assert allowed.status_code == 200 and set(allowed.json()) == {"token"}
    assert (_sessions(refused_id), _sessions(allowed_id)) == (0, 1)
    with db_session() as session:
        user = session.get(User, refused_id)
        assert user is not None and user.first_login_at is None


def test_the_gate_is_asked_only_once_the_credentials_hold(site: ExtensionSite) -> None:
    variants = _enable_recording(site)
    _account("closed@example.org")
    _account("unverified@example.org", verified=False)

    wrong = _login("closed@example.org", "WrongPass123!")
    unknown = _login("nobody@example.org")
    unverified = _login("unverified@example.org")

    for answer in (wrong, unknown, unverified):
        assert (answer.status_code, answer.json()) == (401, {"detail": "invalid credentials"})
    assert variants.ASKED == []


def _enable_recording(site: ExtensionSite) -> Any:
    _enable(site, "recording_login")
    from sample_extension import point_variants

    return point_variants


def test_a_google_sign_in_is_refused_but_a_google_signup_is_not_asked(
    site: ExtensionSite, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    _enable(site, "closing_login")
    settings.google_oauth_client_id = GOOGLE_CLIENT
    identity = GoogleIdentity(
        subject="google-sub-1", email="closed@gmail.com", email_verified=True, given_name="Cy"
    )
    patch_api(monkeypatch, "verify_google_id_token", lambda credential, client_id: identity)
    client = TestClient(create_app())

    signup = client.post("/auth/google", json={"credential": "g" * 120, "intent": "signup"})
    login = client.post("/auth/google", json={"credential": "g" * 120, "intent": "login"})

    assert signup.status_code == 200 and signup.json()["token"]
    assert (login.status_code, login.json()) == (403, REFUSED)


def test_the_second_factor_is_not_asked_of_a_refused_account_and_is_checked_again(
    site: ExtensionSite,
) -> None:
    _enable(site, "closing_login")
    client = TestClient(create_app())
    created = client.post(
        "/auth/register",
        json={"email": "later@example.org", "password": PASSWORD, "name": "Lu", "org_name": "L"},
    )
    client.headers["Authorization"] = f"Bearer {created.json()['token']}"
    secret = client.post("/auth/2fa/setup", json={"password": PASSWORD}).json()["secret"]
    assert client.post("/auth/2fa/enable", json={"code": totp_code(secret)}).status_code == 200
    challenge = _login("later@example.org").json()["challenge"]
    with db_session() as session:
        session.execute(
            update(User).where(User.email == "later@example.org").values(email="closed@example.org")
        )

    second_factor = TestClient(create_app()).post(
        "/auth/2fa/verify", json={"challenge": challenge, "code": totp_code(secret)}
    )
    password_stage = _login("closed@example.org")

    assert (second_factor.status_code, second_factor.json()) == (403, REFUSED)
    assert (password_stage.status_code, password_stage.json()) == (403, REFUSED)
    with db_session() as session:
        spent = session.scalar(
            select(AuthToken.revoked_at).where(AuthToken.kind == "mfa_challenge")
        )
        assert spent is None


def test_a_refused_account_cannot_sign_in_by_confirming_its_email(site: ExtensionSite) -> None:
    _enable(site, "closing_login")
    user_id = _account("closed@example.org", verified=False)
    with db_session() as session:
        user = session.get(User, user_id)
        assert user is not None
        raw = create_email_verification_token(session, user)

    confirmed = TestClient(create_app()).post("/auth/verify", json={"token": raw})

    assert (confirmed.status_code, confirmed.json()) == (403, REFUSED)
    with db_session() as session:
        user = session.get(User, user_id)
        assert user is not None and user.email_verified_at is None
    assert _sessions(user_id) == 0


@pytest.mark.parametrize(
    ("variant", "logged"),
    [("failing_login", "failed (RuntimeError)"), ("vague_login", "answered str")],
)
def test_a_gate_that_fails_refuses(
    site: ExtensionSite, caplog: pytest.LogCaptureFixture, variant: str, logged: str
) -> None:
    _enable(site, variant)
    _account("open@example.org")

    with caplog.at_level(logging.ERROR, logger="sixsentences_server.extension_hooks"):
        refused = _login("open@example.org")

    assert (refused.status_code, refused.json()) == (403, REFUSED)
    assert [record.getMessage() for record in caplog.records] == [
        f"the login gate of extension {variant!r} {logged}; the sign-in is refused"
    ]
    assert "open@example.org" not in caplog.text and "broken" not in caplog.text


def test_the_sample_refuses_an_account_whose_access_ended(site: ExtensionSite) -> None:
    _enable(site, "sample")
    from sample_extension.models import accounts

    ended = _account("ended@example.org")
    running = _account("running@example.org")
    _account("open@example.org")
    now = datetime.now(UTC)
    with db_session() as session:
        for user_id, end in ((ended, now - timedelta(days=1)), (running, now + timedelta(days=1))):
            session.execute(
                update(accounts).where(accounts.c.user_id == user_id).values(expires_at=end)
            )
        session.execute(update(User).where(User.id == ended).values(first_login_at=now))

    answers = [_login(f"{name}@example.org").status_code for name in ("ended", "running", "open")]
    assert answers == [403, 200, 200]


def test_an_async_gate_stops_loading(site: ExtensionSite) -> None:
    site.enable("async_login")

    with pytest.raises(ExtensionError, match="sets login_allowed to an async or generator"):
        extensions.loaded()
