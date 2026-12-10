"""An extension decides which chat models an account may use."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from typing import Any

import pytest
from extension_site import POINT_VARIANTS, SAMPLE, ExtensionSite
from fastapi.testclient import TestClient
from sqlalchemy import select

import sixsentences_server.extension_hooks as extension_hooks
from sixsentences_server import extensions
from sixsentences_server.api.app import create_app
from sixsentences_server.api.shared.models import _resolve_chat_model_for
from sixsentences_server.config import Settings
from sixsentences_server.core.auth import AuthContext
from sixsentences_server.core.db import Org, User, db_session
from sixsentences_server.extensions import ExtensionError, ModelAccess
from sixsentences_server.llm.models import AUTO_ID, available_chat_models

PASSWORD = "StrongPass123!"
LOCKED = [model.id for model in available_chat_models() if model.locked]


@pytest.fixture
def site(settings: Settings, extension_site: ExtensionSite) -> Iterator[ExtensionSite]:
    """The sample extension and the point variants, installed but not yet enabled."""
    del settings
    extension_site.install("sample-extension", SAMPLE)
    extension_site.install("point-variants", POINT_VARIANTS)
    yield extension_site


def _client() -> tuple[TestClient, AuthContext]:
    """A signed-in owner of a new workspace, and the context of that account."""
    client = TestClient(create_app())
    created = client.post(
        "/auth/register",
        json={"email": "ada@example.org", "password": PASSWORD, "name": "Ada", "org_name": "Lab"},
    )
    assert created.status_code == 201, created.text
    client.headers["Authorization"] = f"Bearer {created.json()['token']}"
    body = created.json()
    ctx = AuthContext(
        user_id=body["user"]["id"],
        org_id=body["org_id"],
        token_id=1,
        role="owner",
        email="ada@example.org",
    )
    return client, ctx


def _resolved(ctx: AuthContext, model_id: str | None) -> str:
    with db_session() as session:
        return _resolve_chat_model_for(session, ctx, model_id).id


def test_an_extension_can_keep_locked_models_locked(site: ExtensionSite) -> None:
    site.enable("locked_models")
    client, ctx = _client()

    answer = client.get("/models").json()

    assert answer["scope"] == "limited"
    assert [model["locked"] for model in answer["models"]] == [
        model.locked for model in available_chat_models()
    ]
    assert LOCKED
    for model_id in LOCKED:
        assert _resolved(ctx, model_id) == AUTO_ID
    unlocked = next(model.id for model in available_chat_models() if not model.locked)
    assert _resolved(ctx, unlocked) == unlocked


def test_the_sample_keeps_locked_models_for_its_starter_workspaces(site: ExtensionSite) -> None:
    site.enable("sample")
    client, ctx = _client()
    open_answer = client.get("/models").json()
    open_resolution = _resolved(ctx, LOCKED[0])
    with db_session() as session:
        org = session.get(Org, ctx.org_id)
        assert org is not None
        org.plan = "sample_starter"

    starter_answer = client.get("/models").json()

    assert open_answer["scope"] == "community"
    assert all(model["locked"] is False for model in open_answer["models"])
    assert open_resolution == LOCKED[0]
    assert starter_answer["scope"] == "sample_starter"
    assert any(model["locked"] for model in starter_answer["models"])
    assert _resolved(ctx, LOCKED[0]) == AUTO_ID


@pytest.mark.parametrize(
    ("variant", "logged"),
    [
        ("failing_model_access", "failed (RuntimeError)"),
        ("vague_model_access", "answered dict"),
        ("wordless_model_access", "failed (ValueError)"),
    ],
)
def test_a_failing_decision_keeps_locked_models_locked(
    site: ExtensionSite, caplog: pytest.LogCaptureFixture, variant: str, logged: str
) -> None:
    site.enable(variant)
    client, ctx = _client()

    with caplog.at_level(logging.ERROR, logger="sixsentences_server.extension_hooks"):
        answer = client.get("/models").json()
        resolved = _resolved(ctx, LOCKED[0])

    assert answer["scope"] == "restricted"
    assert [model["locked"] for model in answer["models"]] == [
        model.locked for model in available_chat_models()
    ]
    assert resolved == AUTO_ID
    messages = {record.getMessage() for record in caplog.records}
    assert messages == {
        f"the model access of extension {variant!r} {logged}; locked models stay locked"
    }
    assert "broken" not in caplog.text


def test_a_decision_that_breaks_its_transaction_leaves_the_request_usable(
    site: ExtensionSite,
) -> None:
    site.enable("breaking_model_access")
    client, ctx = _client()

    estimate = client.post("/usage/estimate", json={"mode": "ask", "model": LOCKED[0]})
    with db_session() as session:
        assert _resolve_chat_model_for(session, ctx, LOCKED[0]).id == AUTO_ID
        assert session.scalar(select(User.email).where(User.id == ctx.user_id)) == ctx.email

    assert estimate.status_code == 200, estimate.text


def test_without_a_provider_no_session_is_opened(
    site: ExtensionSite, monkeypatch: pytest.MonkeyPatch
) -> None:
    site.enable("neutral_points")
    _, ctx = _client()
    site.enable()

    def refuse(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("a session was opened")

    monkeypatch.setattr(extension_hooks, "db_session", refuse)

    assert extension_hooks.model_access(ctx) == ModelAccess(unlocked=True, scope="community")


@pytest.mark.parametrize(
    ("names", "message"),
    [
        (
            ("locked_models", "neutral_points"),
            "extensions 'locked_models', 'neutral_points' all provide the model access",
        ),
        (("async_model_access",), "sets model_access to an async or generator function"),
    ],
)
def test_model_access_of_the_wrong_shape_stops_loading(
    site: ExtensionSite, names: tuple[str, ...], message: str
) -> None:
    site.enable(*names)

    with pytest.raises(ExtensionError, match=message):
        extensions.loaded()


def test_model_access_is_a_word_and_a_flag() -> None:
    for arguments in ((1, "community"), (True, "Full Access"), (True, ""), (False, None)):
        with pytest.raises(ValueError):
            ModelAccess(*arguments)  # type: ignore[arg-type]
