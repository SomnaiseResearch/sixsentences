"""Without SIX_EXTENSIONS the hooked paths answer and store what they did before the hooks.

Signup, sign-in, ``/auth/me``, the legal gate, account export, account deletion and
journal replay all run extension hooks. Every expected value below was recorded
from the community before those hooks existed, so a change that leaks into the
community path fails here. The one deliberate change is ``GET /auth/signup-status``,
which now also names the notice versions a signup has to accept, so the web client
sends the versions the API checks. Each test also runs with an enabled extension
whose hooks all keep the community decision, which has to change nothing either.
"""

from __future__ import annotations

import hashlib
import io
import json
import zipfile
from collections.abc import Iterator

import pytest
from api_seams import patch_api
from extension_site import HOOK_VARIANTS, ExtensionSite
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from sixsentences_server.api.app import create_app
from sixsentences_server.config import Settings
from sixsentences_server.core.auth import add_member, provision_owner
from sixsentences_server.core.db import Org, Project, User, UserLegalEventRow, db_session, init_db
from sixsentences_server.core.google_auth import GoogleIdentity
from sixsentences_server.ops.erasure import (
    cleanup_replayed_erasure_artifacts,
    replay_erasure_events,
    verify_erasure_events,
)
from sixsentences_server.ops.erasure_ledger import append_event, read_events

VERSION = "community-operator-v1"
PASSWORD = "StrongPass123!"
GOOGLE_CLIENT = "browser-client.apps.googleusercontent.com"
ACCEPTANCE = {
    "age_requirement_confirmed": True,
    "terms_accepted": True,
    "terms_version": VERSION,
    "privacy_acknowledged": True,
    "privacy_version": VERSION,
    "marketing_consent": True,
}
NOTICE = "http://localhost:3000/privacy"
VERSIONS = {"terms_version": VERSION, "privacy_version": VERSION, "dpa_version": VERSION}
EMPTY = hashlib.sha256(b"").hexdigest()
SIGNUP_EVENTS = [
    (
        "minimum_age",
        "operator-age-v1",
        "age_confirmed",
        "en",
        "I confirm that I meet this deployment's minimum account age.",
        "",
        EMPTY,
        "",
        "owner",
    ),
    (
        "terms",
        VERSION,
        "contract_accepted",
        "en",
        f"Accepted operator-provided terms version {VERSION}.",
        "",
        EMPTY,
        "",
        "owner",
    ),
    (
        "privacy",
        VERSION,
        "notice_presented",
        "en",
        "Operator privacy information made available; this is not consent.",
        NOTICE,
        hashlib.sha256(NOTICE.encode()).hexdigest(),
        "",
        "owner",
    ),
]
JOURNAL_FIELDS = {
    "format",
    "event_id",
    "recorded_at",
    "subject",
    "reason",
    "org_id",
    "user_id",
    "email_digest",
    "previous_signature",
    "signature",
}


@pytest.fixture(params=["no extension", "neutral extension"])
def community(
    request: pytest.FixtureRequest, settings: Settings, extension_site: ExtensionSite
) -> Iterator[Settings]:
    """The community with its account notices enforced and no extension, or a neutral one."""
    if request.param == "neutral extension":
        extension_site.install("hook-variants", HOOK_VARIANTS)
        extension_site.enable("neutral")
    else:
        extension_site.enable()
    settings.enforce_legal_acceptance = True
    yield settings


def _events(user_id: int) -> list[tuple[str, ...]]:
    """The stored legal events of one account, oldest first."""
    with db_session() as session:
        rows = session.scalars(
            select(UserLegalEventRow)
            .where(UserLegalEventRow.user_id == user_id)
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
                row.actor_role,
            )
            for row in rows
        ]


def _signed_up(client: TestClient, email: str = "ada@example.org") -> tuple[int, int]:
    """Register an owner with every notice accepted and sign the client in."""
    created = client.post(
        "/auth/register",
        json={"email": email, "password": PASSWORD, "name": "Ada", "org_name": email, **ACCEPTANCE},
    )
    assert created.status_code == 201, created.text
    client.headers["Authorization"] = f"Bearer {created.json()['token']}"
    return created.json()["user"]["id"], created.json()["org_id"]


def test_password_signup_and_sign_in_answer_and_store_as_before(community: Settings) -> None:
    client = TestClient(create_app())

    status = client.get("/auth/signup-status")
    incomplete = client.post(
        "/auth/register", json={"email": "ada@example.org", "password": PASSWORD, "name": "Ada"}
    )
    created = client.post(
        "/auth/register",
        json={
            "email": " Ada@Example.org ",
            "password": PASSWORD,
            "name": "Ada",
            "org_name": "Lab",
            **ACCEPTANCE,
        },
    )
    login = client.post("/auth/login", json={"email": "ada@example.org", "password": PASSWORD})
    refused = client.post("/auth/login", json={"email": "ada@example.org", "password": "wrong"})

    assert (status.status_code, status.json()) == (200, {"enabled": True, **VERSIONS})
    assert status.headers["cache-control"] == "no-store"
    assert (incomplete.status_code, incomplete.json()) == (
        400,
        {"detail": "Confirm the deployment's minimum account age."},
    )
    assert created.status_code == 201
    body = created.json()
    assert set(body) == {"token", "verification_required", "user", "org_id"}
    assert body["verification_required"] is False
    assert body["user"] == {"id": body["user"]["id"], "email": "ada@example.org", "role": "owner"}
    assert _events(body["user"]["id"]) == SIGNUP_EVENTS
    with db_session() as session:
        user = session.get(User, body["user"]["id"])
        assert user is not None
        assert (user.terms_version, user.privacy_version, user.dpa_version) == (
            VERSION,
            VERSION,
            None,
        )
        assert (
            user.marketing_consent,
            user.marketing_consent_version,
            user.marketing_consent_at,
        ) == (False, None, None)
        assert user.age_requirement_confirmed_at is not None
        assert user.terms_accepted_at is not None
        assert user.privacy_acknowledged_at is not None
    assert login.status_code == 200 and set(login.json()) == {"token"}
    assert (refused.status_code, refused.json()) == (401, {"detail": "invalid credentials"})


def test_a_signup_with_email_verification_answers_as_before(community: Settings) -> None:
    community.require_email_verification = True
    client = TestClient(create_app())

    created = client.post(
        "/auth/register",
        json={"email": "grace@example.org", "password": PASSWORD, "name": "Grace", **ACCEPTANCE},
    )

    assert (created.status_code, created.json()) == (
        201,
        {"verification_required": True, "email_sent": True, "email": "grace@example.org"},
    )
    with db_session() as session:
        user = session.scalar(select(User).where(User.email == "grace@example.org"))
        assert user is not None and user.email_verified_at is None
        user_id = user.id
    assert _events(user_id) == SIGNUP_EVENTS


def test_closed_signup_refuses_as_before(
    community: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    community.self_signup = False
    community.google_oauth_client_id = GOOGLE_CLIENT
    identity = GoogleIdentity(
        subject="google-sub-1", email="grace@gmail.com", email_verified=True, given_name="Grace"
    )
    patch_api(monkeypatch, "verify_google_id_token", lambda credential, client_id: identity)
    client = TestClient(create_app())

    status = client.get("/auth/signup-status")
    password = client.post(
        "/auth/register",
        json={"email": "ada@example.org", "password": PASSWORD, "name": "Ada", **ACCEPTANCE},
    )
    google = client.post(
        "/auth/google", json={"credential": "g" * 120, "intent": "signup", **ACCEPTANCE}
    )

    assert (status.status_code, status.json()) == (200, {"enabled": False, **VERSIONS})
    assert (password.status_code, password.json()) == (
        403,
        {"detail": "Registration is disabled by this deployment."},
    )
    assert (google.status_code, google.json()) == (
        403,
        {"detail": "Registration is currently paused. Please check back soon."},
    )
    with db_session() as session:
        assert session.scalar(select(func.count()).select_from(User)) == 0


def test_google_signup_answers_and_stores_as_before(
    community: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    community.google_oauth_client_id = GOOGLE_CLIENT
    identity = GoogleIdentity(
        subject="google-sub-1", email="grace@gmail.com", email_verified=True, given_name="Grace"
    )
    patch_api(monkeypatch, "verify_google_id_token", lambda credential, client_id: identity)
    client = TestClient(create_app())

    created = client.post(
        "/auth/google", json={"credential": "g" * 120, "intent": "signup", **ACCEPTANCE}
    )
    signed_in = client.post("/auth/google", json={"credential": "g" * 120, "intent": "login"})

    assert created.status_code == 200
    body = created.json()
    assert set(body) == {"token", "verification_required", "user", "org_id"}
    assert body["user"] == {"id": body["user"]["id"], "email": "grace@gmail.com", "role": "owner"}
    assert _events(body["user"]["id"]) == SIGNUP_EVENTS
    assert signed_in.status_code == 200
    assert set(signed_in.json()) == {"token", "verification_required", "user", "org_id"}


def test_me_and_the_legal_gate_answer_and_store_as_before(community: Settings) -> None:
    client = TestClient(create_app())
    user_id, org_id = _signed_up(client)

    me = client.get("/auth/me")
    gated = client.get("/projects")
    wrong = client.post(
        "/auth/legal-acceptance",
        json={
            "dpa_accepted": True,
            "dpa_version": "an-older-version",
            "controller_name": "Example Lab",
            "controller_authority_confirmed": True,
        },
    )
    accepted = client.post(
        "/auth/legal-acceptance",
        json={
            "dpa_accepted": True,
            "dpa_version": VERSION,
            "controller_name": "Example Lab",
            "controller_authority_confirmed": True,
        },
    )
    open_again = client.get("/projects")
    stale_notice = client.post("/auth/privacy-notice", json={"privacy_version": "old"})
    notice = client.post("/auth/privacy-notice", json={"privacy_version": VERSION})
    after = client.get("/auth/me")

    assert me.status_code == 200
    assert me.json() == {
        "user_id": user_id,
        "email": "ada@example.org",
        "org_id": org_id,
        "role": "owner",
        "first_name": "Ada",
        "language": "en",
        "assistant_preferences": {
            "detail": "balanced",
            "tone": "academic",
            "format": "adaptive",
            "custom_instructions": "",
        },
        "onboarded": False,
        "two_factor_enabled": False,
        "terms_version": VERSION,
        "privacy_version": VERSION,
        "dpa_version": None,
        "current_terms_version": VERSION,
        "current_privacy_version": VERSION,
        "current_dpa_version": VERSION,
        "legal_reaccept_required": True,
        "legal_requirements": {
            "age": False,
            "terms": False,
            "dpa": True,
            "dpa_can_accept": True,
            "privacy": False,
        },
        "legal_controller_name": None,
        "privacy_notice_update_available": False,
    }
    assert (gated.status_code, gated.json()) == (
        428,
        {
            "detail": {
                "code": "legal_reaccept_required",
                "message": "Accept the current legal documents before using the product.",
                "current_terms_version": VERSION,
                "current_privacy_version": VERSION,
                "current_dpa_version": VERSION,
            }
        },
    )
    assert (wrong.status_code, wrong.json()) == (
        400,
        {"detail": "Name the controller, confirm your authority and accept the current DPA."},
    )
    assert accepted.status_code == 200
    assert set(accepted.json()) == {
        "terms_version",
        "privacy_version",
        "dpa_version",
        "accepted_at",
    }
    assert [
        accepted.json()[key] for key in ("terms_version", "privacy_version", "dpa_version")
    ] == [
        VERSION,
        VERSION,
        VERSION,
    ]
    assert _events(user_id)[3:] == [
        (
            "operator_agreement",
            VERSION,
            "contract_accepted",
            "en",
            f"Accepted operator-provided operator_agreement version {VERSION}.",
            "",
            EMPTY,
            "Example Lab",
            "owner",
        )
    ]
    assert open_again.status_code == 200
    assert (stale_notice.status_code, stale_notice.json()) == (
        400,
        {"detail": "Open the current Privacy Notice."},
    )
    assert (notice.status_code, notice.json()) == (200, {"privacy_version": VERSION})
    assert len(_events(user_id)) == 4
    assert after.json()["legal_controller_name"] == "Example Lab"
    assert after.json()["legal_reaccept_required"] is False


def test_account_export_answers_as_before(community: Settings) -> None:
    client = TestClient(create_app())
    _signed_up(client)
    community.enforce_legal_acceptance = False
    assert client.post("/projects", json={"name": "Study"}).status_code == 200

    refused = client.post("/auth/account/export", json={"password": "wrong"})
    exported = client.post("/auth/account/export", json={"password": PASSWORD})

    assert (refused.status_code, refused.json()) == (
        403,
        {"detail": "That password is not correct."},
    )
    assert exported.status_code == 200
    archive = zipfile.ZipFile(io.BytesIO(exported.content))
    manifest = json.loads(archive.read("manifest.json"))
    schema = json.loads(archive.read("schema.json"))
    tables = {
        "account": 1,
        "project_events": 1,
        "projects": 1,
        "user_legal_events": 3,
        "workspace": 1,
    }
    assert manifest["inventory"] == {
        "scope": "workspace",
        "tables": tables,
        "excluded": [
            "password hashes",
            "session and API-key hashes",
            "MFA secrets and recovery hashes",
            "connector and webhook credentials",
            "share and invitation capabilities",
            "internal storage paths",
            "other workspace members' account profiles",
        ],
    }
    assert sorted(archive.namelist()) == sorted(
        ["manifest.json", "schema.json", "README.txt", *(f"data/{name}.json" for name in tables)]
    )
    assert sorted(schema["tables"]) == sorted(tables)
    account = json.loads(archive.read("data/account.json"))
    assert account[0]["email"] == "ada@example.org"
    assert "password_hash" not in account[0]


def test_account_deletion_answers_journals_and_removes_as_before(community: Settings) -> None:
    community.enforce_legal_acceptance = False
    client = TestClient(create_app())
    owner_id, org_id = _signed_up(client)
    with db_session() as session:
        member_id = add_member(session, org_id, "lin@example.org", PASSWORD, "member", "Lin").id
    member = TestClient(create_app())
    signed_in = member.post("/auth/login", json={"email": "lin@example.org", "password": PASSWORD})
    member.headers["Authorization"] = f"Bearer {signed_in.json()['token']}"

    member_refused = member.request("DELETE", "/auth/account", json={"password": "wrong"})
    member_deleted = member.request("DELETE", "/auth/account", json={"password": PASSWORD})
    owner_deleted = client.request("DELETE", "/auth/account", json={"password": PASSWORD})

    assert (member_refused.status_code, member_refused.json()) == (
        403,
        {"detail": "That password is not correct."},
    )
    assert (member_deleted.status_code, member_deleted.json()) == (200, {"deleted": "account"})
    assert (owner_deleted.status_code, owner_deleted.json()) == (
        200,
        {"deleted": "workspace", "storage_cleanup": "complete"},
    )
    events = read_events(community)
    assert [(e.subject, e.reason, e.org_id, e.user_id) for e in events] == [
        ("member", "account_request", org_id, member_id),
        ("workspace", "account_request", org_id, owner_id),
    ]
    lines = community.resolved_erasure_ledger_path.read_text(encoding="utf-8").splitlines()
    assert [set(json.loads(line)) for line in lines] == [JOURNAL_FIELDS, JOURNAL_FIELDS]
    with db_session() as session:
        assert session.get(Org, org_id) is None
        assert session.scalar(select(func.count()).select_from(User)) == 0
        assert session.scalar(select(func.count()).select_from(UserLegalEventRow)) == 0


def test_journal_replay_reports_as_before(community: Settings) -> None:
    init_db()
    with db_session() as session:
        owner = provision_owner(session, "replay@example.org", PASSWORD, "Replay Lab")
        member = add_member(session, owner.org_id, "member@example.org", PASSWORD, "member")
        orphan = Org(name="Orphan Lab")
        session.add(orphan)
        session.flush()
        session.add(Project(org_id=owner.org_id, name="Restored study"))
        org_id, owner_id, member_id, orphan_id = owner.org_id, owner.id, member.id, orphan.id
    append_event(
        community,
        subject="member",
        reason="account_request",
        email="member@example.org",
        org_id=org_id,
        user_id=member_id,
    )
    append_event(
        community,
        subject="workspace",
        reason="account_request",
        email="replay@example.org",
        org_id=org_id,
        user_id=owner_id,
    )
    append_event(
        community,
        subject="orphan_workspace",
        reason="admin_request",
        email=f"orphan-workspace:{orphan_id}",
        org_id=orphan_id,
    )

    verified = verify_erasure_events(community)
    with db_session() as session:
        first = replay_erasure_events(session, settings=community)
    cleanup_replayed_erasure_artifacts(first, community)
    with db_session() as session:
        again = replay_erasure_events(session, settings=community)
    cleanup_replayed_erasure_artifacts(again, community)

    assert set(verified) == {
        "format",
        "kind",
        "verified_at",
        "verified_events",
        "last_signature",
        "contains_user_content",
        "passed",
    }
    assert (verified["verified_events"], verified["passed"]) == (3, True)
    for report in (first, again):
        assert set(report) == {
            "format",
            "kind",
            "completed_at",
            "verified_events",
            "applied",
            "already_absent",
            "last_signature",
            "contains_user_content",
            "passed",
        }
        assert (report["kind"], report["verified_events"], report["passed"]) == (
            "erasure_replay",
            3,
            True,
        )
    assert list(first["applied"].items()) == [
        ("workspace", 1),
        ("orphan_workspace", 1),
        ("member", 1),
    ]
    assert list(first["already_absent"].items()) == [
        ("workspace", 0),
        ("orphan_workspace", 0),
        ("member", 0),
    ]
    assert list(again["applied"].items()) == [
        ("workspace", 0),
        ("orphan_workspace", 0),
        ("member", 0),
    ]
    assert list(again["already_absent"].items()) == [
        ("workspace", 1),
        ("orphan_workspace", 1),
        ("member", 1),
    ]
    with db_session() as session:
        assert session.get(Org, org_id) is None and session.get(Org, orphan_id) is None
        assert session.scalar(select(func.count()).select_from(User)) == 0
