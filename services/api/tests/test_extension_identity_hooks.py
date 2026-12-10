"""Identity hooks of the sample extension: signup, account fields, the legal gate and documents."""

from __future__ import annotations

import hashlib
import logging
import sys
from collections.abc import Iterator

import pytest
from api_seams import patch_api
from extension_site import HOOK_VARIANTS, SAMPLE, ExtensionSite
from fastapi.testclient import TestClient
from httpx import Response
from pydantic import ValidationError
from sqlalchemy import func, select

from sixsentences_server import extensions
from sixsentences_server.api.app import create_app
from sixsentences_server.api.startup import warn_about_configuration
from sixsentences_server.config import Settings
from sixsentences_server.core.auth import provision_owner
from sixsentences_server.core.db import User, UserLegalEventRow, db_session, init_db
from sixsentences_server.core.google_auth import GoogleIdentity
from sixsentences_server.core.legal import (
    LegalVersions,
    legal_versions,
    record_age_confirmation,
    record_contract_acceptance,
    record_privacy_notice,
)
from sixsentences_server.extensions import ExtensionError, SignupAttempt, SignupDecision

PASSWORD = "StrongPass123!"
GOOGLE_CLIENT = "browser-client.apps.googleusercontent.com"
INVITATION = "sample-invitation-0123456789"
COMMUNITY_ACCEPTANCE = {
    "age_requirement_confirmed": True,
    "terms_accepted": True,
    "terms_version": "community-operator-v1",
    "privacy_version": "community-operator-v1",
}
SAMPLE_ACCEPTANCE = {
    "age_requirement_confirmed": True,
    "terms_accepted": True,
    "terms_version": "sample-terms-2",
    "privacy_version": "sample-privacy-2",
}
COMMUNITY_ACCOUNT_FIELDS = {
    "user_id",
    "email",
    "org_id",
    "role",
    "first_name",
    "language",
    "assistant_preferences",
    "onboarded",
    "two_factor_enabled",
    "terms_version",
    "privacy_version",
    "dpa_version",
    "current_terms_version",
    "current_privacy_version",
    "current_dpa_version",
    "legal_reaccept_required",
    "legal_requirements",
    "legal_controller_name",
    "privacy_notice_update_available",
}


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


@pytest.fixture
def site(settings: Settings, extension_site: ExtensionSite) -> Iterator[ExtensionSite]:
    """The sample extension and the hook variants, installed but not yet enabled."""
    del settings
    extension_site.install("sample-extension", SAMPLE)
    extension_site.install("hook-variants", HOOK_VARIANTS)
    yield extension_site


def _register(client: TestClient, email: str, **extra: object) -> Response:
    body = {"email": email, "password": PASSWORD, "name": "Ada", "org_name": email}
    return client.post("/auth/register", json={**body, **extra})


def _google(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, email: str, intent: str = "signup"
) -> Response:
    identity = GoogleIdentity(
        subject=f"sub-{email}", email=email, email_verified=True, given_name="Grace"
    )
    patch_api(monkeypatch, "verify_google_id_token", lambda credential, client_id: identity)
    return client.post("/auth/google", json={"credential": "g" * 120, "intent": intent})


def _accounts() -> int:
    with db_session() as session:
        return int(session.scalar(select(func.count()).select_from(User)) or 0)


def _events(email: str) -> list[tuple[str, ...]]:
    with db_session() as session:
        user = session.scalar(select(User).where(User.email == email))
        assert user is not None
        rows = session.scalars(
            select(UserLegalEventRow)
            .where(UserLegalEventRow.user_id == user.id)
            .order_by(UserLegalEventRow.id)
        ).all()
        return [
            (
                row.document_id,
                row.version,
                row.event_kind,
                row.language,
                row.declaration,
                row.document_content,
                row.content_sha256,
                row.controller_name,
            )
            for row in rows
        ]


def test_an_extension_can_close_signup_but_never_open_it(
    site: ExtensionSite, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    site.enable("sample")
    settings.google_oauth_client_id = GOOGLE_CLIENT
    client = TestClient(create_app())
    assert client.get("/auth/signup-status").json()["enabled"] is True

    monkeypatch.setenv("SIX_SAMPLE_SIGNUP_PAUSED", "1")
    paused = client.get("/auth/signup-status")
    password = _register(client, "ada@example.org")
    google = _google(client, monkeypatch, "grace@gmail.com")

    assert paused.json()["enabled"] is False
    assert (password.status_code, password.json()) == (
        403,
        {"detail": "Registration is disabled by this deployment."},
    )
    assert (google.status_code, google.json()) == (
        403,
        {"detail": "Registration is currently paused. Please check back soon."},
    )
    assert _accounts() == 0

    monkeypatch.delenv("SIX_SAMPLE_SIGNUP_PAUSED")
    settings.self_signup = False
    assert client.get("/auth/signup-status").json()["enabled"] is False
    assert _register(client, "ada@example.org").status_code == 403


def test_a_gate_refuses_one_attempt_and_admits_an_invited_one_while_signup_is_closed(
    site: ExtensionSite, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    site.enable("sample")
    settings.google_oauth_client_id = GOOGLE_CLIENT
    monkeypatch.setenv("SIX_SAMPLE_INVITATION", INVITATION)
    client = TestClient(create_app())

    blocked = _register(client, "mallory@blocked.example")
    blocked_google = _google(client, monkeypatch, "mallory@blocked.example")
    settings.self_signup = False
    client = TestClient(create_app())
    uninvited = _register(client, "ada@example.org")
    client.headers["X-Sample-Invitation"] = "not-the-invitation"
    guessed = _register(client, "ada@example.org")
    client.headers["X-Sample-Invitation"] = INVITATION
    invited = _register(client, "ada@example.org")
    invited_but_blocked = _register(client, "eve@blocked.example")

    assert (blocked.status_code, blocked_google.status_code) == (403, 403)
    assert uninvited.status_code == 403
    assert guessed.status_code == 403
    assert invited.status_code == 201
    assert invited_but_blocked.status_code == 403
    with db_session() as session:
        assert session.scalars(select(User.email)).all() == ["ada@example.org"]
    assert client.get("/auth/signup-status").json()["enabled"] is False


def test_any_deny_refuses_and_any_allow_admits_across_extensions(
    site: ExtensionSite, settings: Settings
) -> None:
    site.enable("sample", "admitting_gate")
    settings.self_signup = False
    client = TestClient(create_app())

    admitted = _register(client, "ada@example.org")
    refused = _register(client, "mallory@blocked.example")

    assert admitted.status_code == 201
    assert refused.status_code == 403
    assert _accounts() == 1


def test_a_gate_sees_the_attempt_without_its_secrets(
    site: ExtensionSite, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    site.enable("recording_gate")
    settings.google_oauth_client_id = GOOGLE_CLIENT
    client = TestClient(create_app())
    client.headers["X-Trace"] = "trace-1"
    client.headers["Cookie"] = "session=private"
    client.headers["Proxy-Authorization"] = "Basic cHJpdmF0ZQ=="
    client.headers["Authorization"] = "Bearer six_ss_private"

    assert _register(client, " Ada@Example.org ").status_code == 201
    del client.headers["Authorization"]
    assert _google(client, monkeypatch, "grace@gmail.com").status_code == 200
    assert _google(client, monkeypatch, "grace@gmail.com", intent="login").status_code == 200

    attempts = sys.modules["sample_extension.hook_variants"].ATTEMPTS
    assert [(attempt.method, attempt.email) for attempt in attempts] == [
        ("password", "ada@example.org"),
        ("google", "grace@gmail.com"),
    ]
    password, google = attempts
    assert password.headers["x-trace"] == "trace-1"
    for withheld in ("authorization", "cookie", "proxy-authorization", "set-cookie"):
        assert withheld not in password.headers, withheld
        assert withheld not in google.headers, withheld
    assert "password" not in password.payload
    assert password.payload["name"] == "Ada"
    assert password.payload["marketing_consent"] is False
    assert "credential" not in google.payload
    assert google.payload["intent"] == "signup"


def test_a_gate_sees_every_value_of_a_repeated_header(site: ExtensionSite) -> None:
    site.enable("recording_gate")
    client = TestClient(create_app())

    created = client.post(
        "/auth/register",
        json={"email": "ada@example.org", "password": PASSWORD, "name": "Ada"},
        headers=[("X-Trace", "first"), ("X-Trace", "second")],
    )

    assert created.status_code == 201
    (attempt,) = sys.modules["sample_extension.hook_variants"].ATTEMPTS
    assert attempt.headers["x-trace"] == "first, second"


def test_a_signup_attempt_never_shows_its_contents() -> None:
    attempt = SignupAttempt(
        method="password",
        email="ada@example.org",
        headers={"x-trace": "trace-secret"},
        payload={"name": "Ada Private"},
    )

    assert repr(attempt) == "SignupAttempt(method='password')"


def test_a_failing_gate_is_logged_without_the_attempt(
    site: ExtensionSite, caplog: pytest.LogCaptureFixture
) -> None:
    site.enable("leaky_signup_gate")
    client = TestClient(create_app())

    with caplog.at_level(logging.DEBUG, logger="sixsentences_server.extension_hooks"):
        refused = _register(client, "ada@example.org")

    assert refused.status_code == 403
    assert "ada@example.org" not in caplog.text
    assert [(record.levelname, record.exc_info) for record in caplog.records] == [("ERROR", None)]
    assert "'leaky_signup_gate'" in caplog.records[0].getMessage()
    assert "RuntimeError" in caplog.records[0].getMessage()


def test_gated_signups_spend_the_signup_rate_limit_before_the_gate_decides(
    site: ExtensionSite,
) -> None:
    site.enable("sample")
    client = TestClient(create_app())

    answers = [_register(client, "mallory@blocked.example").status_code for _ in range(6)]

    assert answers == [403, 403, 403, 403, 403, 429]


@pytest.mark.parametrize(
    ("variant", "status_after"),
    [
        ("failing_signup_check", False),
        ("vague_signup_check", False),
        ("failing_signup_gate", True),
        ("vague_signup_gate", True),
    ],
)
def test_signup_hooks_that_fail_keep_signup_closed(
    site: ExtensionSite,
    caplog: pytest.LogCaptureFixture,
    variant: str,
    status_after: bool,
) -> None:
    site.enable(variant)
    client = TestClient(create_app())

    with caplog.at_level(logging.ERROR, logger="sixsentences_server.extension_hooks"):
        status = client.get("/auth/signup-status")
        refused = _register(client, "ada@example.org")

    assert status.json()["enabled"] is status_after
    assert (refused.status_code, refused.json()) == (
        403,
        {"detail": "Registration is disabled by this deployment."},
    )
    assert _accounts() == 0
    assert any(variant in record.getMessage() for record in caplog.records)


def test_signup_decisions_are_only_the_three_documented_values() -> None:
    assert [decision.value for decision in SignupDecision] == ["allow", "deny", "defer"]


def test_account_fields_join_auth_me_without_touching_community_fields(
    site: ExtensionSite,
) -> None:
    site.enable("sample")
    client = TestClient(create_app())
    registered = _register(client, "ada@example.org")
    client.headers["Authorization"] = f"Bearer {registered.json()['token']}"

    before = client.get("/auth/me").json()
    assert client.post("/sample/notes", json={"body": "first"}).status_code == 201
    after = client.get("/auth/me").json()

    assert set(before) == COMMUNITY_ACCOUNT_FIELDS | {"sample_note_count"}
    assert (before["sample_note_count"], after["sample_note_count"]) == (0, 1)
    assert before["role"] == "owner"


@pytest.mark.parametrize(
    ("enabled", "message"),
    [
        (
            ("colliding_account_fields",),
            "'colliding_account_fields' returns the account field 'role', which the "
            "community already returns",
        ),
        (
            ("sample", "echo_account_fields"),
            "'echo_account_fields' returns the account field 'sample_note_count', which "
            "extension 'sample' already returns",
        ),
        (
            ("failing_account_fields",),
            "'failing_account_fields' could not provide its account fields: the hook is broken",
        ),
    ],
)
def test_account_fields_never_replace_a_field_and_never_go_missing_quietly(
    site: ExtensionSite, enabled: tuple[str, ...], message: str
) -> None:
    site.enable(*enabled)
    client = TestClient(create_app())
    registered = _register(client, "ada@example.org")
    client.headers["Authorization"] = f"Bearer {registered.json()['token']}"

    with pytest.raises(ExtensionError, match=message):
        client.get("/auth/me")


def test_an_exempt_extension_route_stays_usable_while_notices_wait(
    site: ExtensionSite, settings: Settings
) -> None:
    site.enable("sample")
    settings.enforce_legal_acceptance = True
    client = TestClient(create_app())
    registered = _register(client, "ada@example.org", **SAMPLE_ACCEPTANCE)
    assert registered.status_code == 201, registered.text
    client.headers["Authorization"] = f"Bearer {registered.json()['token']}"

    assert client.get("/projects").status_code == 428
    assert client.post("/sample/notes", json={"body": "first"}).status_code == 428
    assert client.get("/sample/notes").json() == []
    assert client.get("/auth/me").status_code == 200
    assert extensions.legal_gate_exempt() == frozenset({("GET", "/sample/notes")})


def test_legal_documents_that_cannot_name_their_versions_stop_startup(
    site: ExtensionSite,
) -> None:
    site.enable("broken_legal_versions")

    with pytest.raises(
        ExtensionError,
        match="legal documents of extension 'broken_legal_versions' cannot name their versions",
    ):
        create_app()


def test_signup_status_names_the_versions_a_signup_has_to_accept(
    site: ExtensionSite, settings: Settings
) -> None:
    site.enable()
    community = TestClient(create_app()).get("/auth/signup-status").json()
    settings.terms_version = "operator-terms-2027"
    configured = TestClient(create_app()).get("/auth/signup-status").json()
    settings.terms_version = ""
    site.enable("sample")
    provided = TestClient(create_app()).get("/auth/signup-status").json()

    assert community == {
        "enabled": True,
        "terms_version": "community-operator-v1",
        "privacy_version": "community-operator-v1",
        "dpa_version": "community-operator-v1",
    }
    assert configured["terms_version"] == "operator-terms-2027"
    assert provided == {
        "enabled": True,
        "terms_version": "sample-terms-2",
        "privacy_version": "sample-privacy-2",
        "dpa_version": "sample-agreement-2",
    }


def test_startup_warns_when_most_accounts_hold_other_notice_versions(
    settings: Settings, extension_site: ExtensionSite, caplog: pytest.LogCaptureFixture
) -> None:
    extension_site.enable()
    init_db()
    with db_session() as session:
        for index, version in enumerate(("community-operator-v1", "community-operator-v1", "v0")):
            owner = provision_owner(session, f"owner{index}@example.org", PASSWORD, f"Lab {index}")
            owner.terms_version = version
            owner.privacy_version = "community-operator-v1"
            owner.dpa_version = version
    settings.enforce_legal_acceptance = True

    with caplog.at_level(logging.WARNING, logger="sixsentences_server.api.startup"):
        warn_about_configuration(settings)
    assert not caplog.records

    settings.terms_version = "operator-terms-2027"
    settings.dpa_version = "operator-agreement-2027"
    with caplog.at_level(logging.WARNING, logger="sixsentences_server.api.startup"):
        warn_about_configuration(settings)

    messages = [record.getMessage() for record in caplog.records]
    assert len(messages) == 2
    assert "terms version is 'operator-terms-2027'" in messages[0]
    assert "'community-operator-v1'" in messages[0] and "428" in messages[0]
    assert "SIX_TERMS_VERSION" in messages[0]
    assert "dpa version is 'operator-agreement-2027'" in messages[1]
    assert "until its owner accepts" in messages[1] and "SIX_DPA_VERSION" in messages[1]

    caplog.clear()
    settings.enforce_legal_acceptance = False
    with caplog.at_level(logging.WARNING, logger="sixsentences_server.api.startup"):
        warn_about_configuration(settings)
    assert not caplog.records


def test_an_acceptance_records_the_versions_the_request_was_checked_against(
    settings: Settings, extension_site: ExtensionSite
) -> None:
    extension_site.enable()
    init_db()
    snapshot = LegalVersions(terms="checked-terms", privacy="checked-privacy", agreement="a")
    with db_session() as session:
        owner = provision_owner(session, "ada@example.org", PASSWORD, "Lab")
        record_age_confirmation(owner, versions=snapshot)
        record_contract_acceptance(owner, "terms", versions=snapshot)
        record_contract_acceptance(owner, "dpa", controller_name="Lab", versions=snapshot)
        record_privacy_notice(owner, versions=snapshot)
        owner_id = owner.id

    with db_session() as session:
        rows = session.execute(
            select(UserLegalEventRow.document_id, UserLegalEventRow.version)
            .where(UserLegalEventRow.user_id == owner_id)
            .order_by(UserLegalEventRow.id)
        ).all()
    assert [tuple(row) for row in rows] == [
        ("minimum_age", "operator-age-v1"),
        ("terms", "checked-terms"),
        ("operator_agreement", "a"),
        ("privacy", "checked-privacy"),
    ]


def test_exempting_a_community_operation_stops_startup(site: ExtensionSite) -> None:
    site.enable("community_exemption")

    with pytest.raises(
        ExtensionError,
        match="'community_exemption' exempts GET /projects from the legal gate, but that is a "
        "community operation",
    ):
        create_app()


def test_the_provider_sets_versions_declarations_and_full_content(
    site: ExtensionSite, settings: Settings
) -> None:
    site.enable("sample")
    settings.enforce_legal_acceptance = True
    from sample_extension.identity import AGREEMENT, PRIVACY, TERMS

    client = TestClient(create_app())
    outdated = _register(client, "ada@example.org", **COMMUNITY_ACCEPTANCE)
    created = _register(client, "ada@example.org", **SAMPLE_ACCEPTANCE, marketing_consent=True)
    quiet = _register(client, "lin@example.org", **SAMPLE_ACCEPTANCE)
    client.headers["Authorization"] = f"Bearer {created.json()['token']}"
    me = client.get("/auth/me").json()
    gated = client.get("/projects")
    client.patch("/auth/preferences", json={"language": "de"})
    accepted = client.post(
        "/auth/legal-acceptance",
        json={
            "dpa_accepted": True,
            "dpa_version": "sample-agreement-2",
            "controller_name": "Example Lab",
            "controller_authority_confirmed": True,
        },
    )
    after = client.get("/auth/me").json()

    assert (outdated.status_code, outdated.json()) == (
        400,
        {"detail": "Accept the current operator terms."},
    )
    assert (created.status_code, quiet.status_code) == (201, 201)
    empty = _sha("")
    assert _events("ada@example.org") == [
        (
            "minimum_age",
            "sample-age-16",
            "age_confirmed",
            "en",
            "I confirm that I am at least 16 years old.",
            "",
            empty,
            "",
        ),
        (
            "terms",
            "sample-terms-2",
            "contract_accepted",
            "en",
            "I accept the sample terms version sample-terms-2.",
            TERMS,
            _sha(TERMS),
            "",
        ),
        (
            "privacy",
            "sample-privacy-2",
            "notice_presented",
            "en",
            "Sample privacy notice made available; not consent.",
            PRIVACY,
            _sha(PRIVACY),
            "",
        ),
        (
            "marketing",
            "sample-updates-1",
            "consent_granted",
            "en",
            "Send me occasional news about the sample extension.",
            "",
            empty,
            "",
        ),
        (
            "sample_agreement",
            "sample-agreement-2",
            "contract_accepted",
            "de",
            "Ich akzeptiere die AVV in der Fassung sample-agreement-2.",
            AGREEMENT,
            _sha(AGREEMENT),
            "Example Lab",
        ),
    ]
    assert [event[0] for event in _events("lin@example.org")] == [
        "minimum_age",
        "terms",
        "privacy",
    ]
    with db_session() as session:
        ada = session.scalar(select(User).where(User.email == "ada@example.org"))
        lin = session.scalar(select(User).where(User.email == "lin@example.org"))
        assert ada is not None and lin is not None
        assert (ada.marketing_consent, ada.marketing_consent_version) == (True, "sample-updates-1")
        assert ada.marketing_consent_at is not None
        assert (lin.marketing_consent, lin.marketing_consent_version) == (False, None)
    assert [me[f"current_{name}_version"] for name in ("terms", "privacy", "dpa")] == [
        "sample-terms-2",
        "sample-privacy-2",
        "sample-agreement-2",
    ]
    assert me["legal_requirements"]["dpa"] is True
    assert gated.json()["detail"]["current_dpa_version"] == "sample-agreement-2"
    assert accepted.status_code == 200
    assert accepted.json()["dpa_version"] == "sample-agreement-2"
    assert after["legal_controller_name"] == "Example Lab"
    assert after["legal_reaccept_required"] is False
    assert client.get("/projects").status_code == 200


def test_documents_that_cannot_be_recorded_create_no_account(
    site: ExtensionSite, settings: Settings
) -> None:
    site.enable("failing_legal_documents")
    settings.enforce_legal_acceptance = True
    client = TestClient(create_app())

    with pytest.raises(RuntimeError, match="the terms could not be read"):
        _register(client, "ada@example.org", **COMMUNITY_ACCEPTANCE)

    assert _accounts() == 0


def test_legal_versions_refuse_values_the_columns_cannot_store() -> None:
    with pytest.raises(ValueError, match="legal terms"):
        LegalVersions(terms="t" * 33, privacy="p", agreement="a")
    with pytest.raises(ValueError, match="legal privacy"):
        LegalVersions(terms="t", privacy=" padded", agreement="a")
    with pytest.raises(ValueError, match="legal marketing"):
        LegalVersions(terms="t", privacy="p", agreement="a", marketing="")
    with pytest.raises(ValueError, match="document id 'terms', which another notice records"):
        LegalVersions(terms="t", privacy="p", agreement="a", agreement_document_id="terms")


def test_community_versions_follow_the_settings_the_web_build_uses(
    settings: Settings, extension_site: ExtensionSite
) -> None:
    extension_site.enable()
    settings.enforce_legal_acceptance = True
    settings.terms_version = "operator-terms-2027"
    settings.privacy_version = "operator-privacy-2027"
    settings.dpa_version = "operator-agreement-2027"
    client = TestClient(create_app())

    outdated = _register(client, "ada@example.org", **COMMUNITY_ACCEPTANCE)
    created = _register(
        client,
        "ada@example.org",
        age_requirement_confirmed=True,
        terms_accepted=True,
        terms_version="operator-terms-2027",
        privacy_version="operator-privacy-2027",
    )
    client.headers["Authorization"] = f"Bearer {created.json()['token']}"
    gated = client.get("/projects")

    assert outdated.status_code == 400
    assert created.status_code == 201
    assert [(event[0], event[1]) for event in _events("ada@example.org")] == [
        ("minimum_age", "operator-age-v1"),
        ("terms", "operator-terms-2027"),
        ("privacy", "operator-privacy-2027"),
    ]
    assert gated.json()["detail"]["current_dpa_version"] == "operator-agreement-2027"
    assert client.get("/auth/me").json()["current_terms_version"] == "operator-terms-2027"


def test_version_settings_are_read_from_the_environment_and_checked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SIX_TERMS_VERSION", "  operator-terms-2027  ")
    monkeypatch.setenv("SIX_PRIVACY_VERSION", "")
    monkeypatch.delenv("SIX_DPA_VERSION", raising=False)
    loaded = Settings(_env_file=None)

    assert (loaded.terms_version, loaded.privacy_version, loaded.dpa_version) == (
        "operator-terms-2027",
        "",
        "",
    )
    with pytest.raises(ValidationError, match="at most 32 printable characters"):
        Settings(_env_file=None, terms_version="v" * 33)
    with pytest.raises(ValidationError, match="at most 32 printable characters"):
        Settings(_env_file=None, dpa_version="agreement\x07")


def test_without_settings_the_community_versions_stay_the_defaults(
    settings: Settings, extension_site: ExtensionSite
) -> None:
    extension_site.enable()

    assert legal_versions() == LegalVersions(
        terms="community-operator-v1",
        privacy="community-operator-v1",
        agreement="community-operator-v1",
        agreement_document_id="operator_agreement",
        age="operator-age-v1",
        marketing=None,
    )
