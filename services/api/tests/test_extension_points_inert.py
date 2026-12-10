"""Without extensions, API key scopes, models, mails, participant notices, email
confirmation and the figure list are what they were.

The scopes of the public API and its OpenAPI document, the answers to API keys, the
model catalog and chat model resolution, the community mails and the participant
notices were recorded from the community before extensions could change them;
``fixtures/mail/community_mails.json`` holds the mails the community rendered then and
``fixtures/participant_notice/community_notices.json`` the notices. A change that leaks
into the community path fails here. Each test also runs with an enabled extension whose
points keep every community decision, which has to change nothing either.
"""

from __future__ import annotations

import dataclasses
import json
from collections.abc import Iterator
from pathlib import Path

import pytest
from extension_site import POINT_VARIANTS, ExtensionSite
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from sixsentences_server import extensions
from sixsentences_server.api.app import create_app
from sixsentences_server.api.shared.models import _resolve_chat_model_for
from sixsentences_server.config import Settings
from sixsentences_server.core.auth import (
    _API_KEY_ROUTE_SCOPES,
    AuthContext,
    api_key_scope_for,
    create_email_verification_token,
    provision_owner,
    public_api_route_scopes,
)
from sixsentences_server.core.db import AuthToken, FigureRow, User, db_session, init_db
from sixsentences_server.core.study_participation import participant_notice
from sixsentences_server.llm.models import AUTO_ID, available_chat_models
from sixsentences_server.mail.templates import (
    password_reset_email,
    signup_verification_email,
    voice_session_email,
)

PASSWORD = "StrongPass123!"
FIXTURES = Path(__file__).parent / "fixtures"
MAILS = json.loads((FIXTURES / "mail" / "community_mails.json").read_text("utf-8"))
NOTICES = json.loads(
    (FIXTURES / "participant_notice" / "community_notices.json").read_text("utf-8")
)


@pytest.fixture(params=["no extension", "neutral extension"])
def community(
    request: pytest.FixtureRequest, settings: Settings, extension_site: ExtensionSite
) -> Iterator[Settings]:
    """The community without extensions, or with one whose points keep every decision."""
    if request.param == "neutral extension":
        extension_site.install("point-variants", POINT_VARIANTS)
        extension_site.enable("neutral_points")
    else:
        extension_site.enable()
    extensions.loaded()
    yield settings


def _client() -> tuple[TestClient, dict[str, str]]:
    """A signed-in owner and the headers of an API key with the research read scope."""
    client = TestClient(create_app())
    created = client.post(
        "/auth/register",
        json={"email": "ada@example.org", "password": PASSWORD, "name": "Ada", "org_name": "Lab"},
    )
    assert created.status_code == 201, created.text
    client.headers["Authorization"] = f"Bearer {created.json()['token']}"
    key = client.post("/auth/api-keys", json={"name": "script", "scopes": ["research:read"]})
    assert key.status_code == 201, key.text
    return client, {"Authorization": f"Bearer {key.json()['api_key']}"}


def test_the_public_api_scopes_are_the_community_ones(community: Settings) -> None:
    scopes = public_api_route_scopes()

    assert scopes == dict(_API_KEY_ROUTE_SCOPES)
    assert scopes is not _API_KEY_ROUTE_SCOPES
    for (method, path), scope in _API_KEY_ROUTE_SCOPES.items():
        assert api_key_scope_for(method.lower(), path) == scope
    assert api_key_scope_for("GET", "/auth/me") is None
    assert api_key_scope_for("DELETE", "/runs/{run_id}") is None


def test_the_public_api_document_lists_the_community_operations(community: Settings) -> None:
    client = TestClient(create_app())

    document = client.get("/public-api/openapi.json").json()

    documented = {
        (method.upper(), path): operation["x-required-scope"]
        for path, operations in document["paths"].items()
        for method, operation in operations.items()
    }
    assert documented == dict(_API_KEY_ROUTE_SCOPES)
    assert list(document["paths"]) == list(dict.fromkeys(path for _, path in _API_KEY_ROUTE_SCOPES))


def test_api_keys_are_answered_as_before(community: Settings) -> None:
    client, key = _client()
    machine = TestClient(create_app())

    allowed = machine.get("/projects", headers=key)
    session_only = machine.get("/auth/me", headers=key)
    missing_scope = machine.post("/projects", headers=key, json={"name": "New"})

    assert allowed.status_code == 200
    assert session_only.status_code == 403
    assert session_only.content == (
        b'{"detail":{"code":"api_key_endpoint_forbidden",'
        b'"message":"This endpoint requires an interactive session."}}'
    )
    assert missing_scope.status_code == 403
    assert missing_scope.content == (
        b'{"detail":{"code":"insufficient_scope",'
        b'"message":"This endpoint requires the research:write scope.",'
        b'"required_scope":"research:write","granted_scopes":["research:read"]}}'
    )


def test_every_model_is_unlocked_as_before(community: Settings) -> None:
    client, _key = _client()
    catalog = available_chat_models()
    locked = [model.id for model in catalog if model.locked]

    answer = client.get("/models").json()

    assert {key: value for key, value in answer.items() if key != "models"} == {
        "scope": "community",
        "default_id": AUTO_ID,
        "routing_mode": "configured",
        "content_scope": "deployment_controlled",
        "runtime_capabilities": {"web_search": False, "pubmed": False},
        "ai_available": False,
    }
    assert [model["id"] for model in answer["models"]] == [model.id for model in catalog]
    assert all(model["locked"] is False for model in answer["models"])
    assert locked
    ctx = AuthContext(user_id=1, org_id=1, token_id=1, role="owner", email="ada@example.org")
    with db_session() as session:
        for model_id in locked:
            assert _resolve_chat_model_for(session, ctx, model_id).id == model_id
        assert _resolve_chat_model_for(session, ctx, "no-such-model").id == AUTO_ID
        assert _resolve_chat_model_for(session, ctx, None).id == AUTO_ID


def test_community_mails_render_as_before(community: Settings) -> None:
    rendered = {
        "password_reset": password_reset_email(
            reset_url='https://app.example/reset?token=t0k&next=<b>"x"'
        ),
        "signup_verification": signup_verification_email(
            first_name=" Ada & <Bob> ", verify_url="https://app.example/verify?token=v&x='y'"
        ),
        "signup_verification_without_name": signup_verification_email(
            first_name="  ", verify_url="https://app.example/verify?token=w"
        ),
        "voice_session": voice_session_email(
            study_title="Study <A> & B",
            participant_label='Participant "7"',
            duration_label="12 min",
            interview_url="https://app.example/interviews/5?x=1&y=2",
        ),
    }

    as_stored = json.loads(
        json.dumps({name: dataclasses.asdict(m) for name, m in rendered.items()})
    )
    assert as_stored == MAILS


def test_participant_notices_render_as_before(community: Settings) -> None:
    information = NOTICES["information"]
    rendered = {}
    for key in NOTICES["notices"]:
        mode, language, variant = key.split(":")
        value = (
            {**information, "legal_basis": "legitimate_interests"}
            if variant == "interests"
            else information
        )
        rendered[key] = participant_notice(
            value, mode=mode, language=language, recording=variant == "recording"
        )

    assert rendered == NOTICES["notices"]


def test_an_email_confirmation_answers_and_stores_as_before(community: Settings) -> None:
    init_db()
    with db_session() as session:
        user = provision_owner(
            session, "lin@example.org", PASSWORD, "Lin Lab", "Lin", email_verified=False
        )
        user_id = user.id
        raw = create_email_verification_token(session, user)
        assert raw is not None

    confirmed = TestClient(create_app()).post("/auth/verify", json={"token": raw})

    assert confirmed.status_code == 200, confirmed.text
    assert set(confirmed.json()) == {"token", "email", "org_id"}
    with db_session() as session:
        stored = session.get(User, user_id)
        assert stored is not None and stored.email_verified_at is not None
        kinds = session.scalars(
            select(AuthToken.kind).where(AuthToken.user_id == user_id).order_by(AuthToken.id)
        ).all()
        assert kinds == ["email_verification", "session"]


def test_the_figure_list_is_what_the_workspace_stores(community: Settings) -> None:
    client, _key = _client()

    listed = client.get("/figures")

    assert listed.status_code == 200
    assert listed.json() == []
    with db_session() as session:
        assert session.scalar(select(func.count()).select_from(FigureRow)) == 0
