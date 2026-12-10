"""An extension adds rows to a workspace list right before the community reads it."""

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
from sixsentences_server.core.db import FigureRow, db_session, init_db
from sixsentences_server.extensions import ExtensionError

PASSWORD = "StrongPass123!"


@pytest.fixture
def site(settings: Settings, extension_site: ExtensionSite) -> Iterator[ExtensionSite]:
    """The sample extension and the point variants, installed but not yet enabled."""
    del settings
    extension_site.install("sample-extension", SAMPLE)
    extension_site.install("point-variants", POINT_VARIANTS)
    yield extension_site


def _enable(site: ExtensionSite, name: str) -> Any:
    """Enable ``name``, create every table and return the point variants module."""
    site.enable(name)
    extensions.loaded()
    init_db()
    from sample_extension import point_variants

    return point_variants


def _owner(email: str, **client: Any) -> tuple[TestClient, int]:
    """A signed-in owner of a new workspace and the workspace id."""
    signed_in = TestClient(create_app(), **client)
    created = signed_in.post(
        "/auth/register",
        json={"email": email, "password": PASSWORD, "name": "Ada", "org_name": f"Lab {email}"},
    )
    assert created.status_code == 201, created.text
    signed_in.headers["Authorization"] = f"Bearer {created.json()['token']}"
    return signed_in, int(created.json()["org_id"])


def _figures(org_id: int) -> int:
    with db_session() as session:
        return int(
            session.scalar(
                select(func.count()).select_from(FigureRow).where(FigureRow.org_id == org_id)
            )
            or 0
        )


def test_what_the_hook_adds_is_listed_in_the_same_answer(site: ExtensionSite) -> None:
    variants = _enable(site, "adding_list")
    client, org_id = _owner("ada@example.org")
    _other, other_org = _owner("lin@example.org")

    first = client.get("/figures")
    second = client.get("/figures")

    assert first.status_code == second.status_code == 200
    assert [figure["config"]["title"] for figure in first.json()] == [variants.EXAMPLE_TITLE]
    assert [figure["id"] for figure in second.json()] == [figure["id"] for figure in first.json()]
    assert [("figures", org_id, "session"), ("figures", org_id, "session")] == variants.LISTED
    assert (_figures(org_id), _figures(other_org)) == (1, 0)


def test_a_hook_that_fails_keeps_nothing_it_added(site: ExtensionSite) -> None:
    _enable(site, "failing_list")
    client, org_id = _owner("ada@example.org", raise_server_exceptions=False)

    failed = client.get("/figures")

    assert failed.status_code == 500
    assert _figures(org_id) == 0


def test_a_hook_that_answers_a_value_stops_the_list(site: ExtensionSite) -> None:
    _enable(site, "returning_list")
    client, org_id = _owner("ada@example.org")

    with pytest.raises(ExtensionError, match="returned list from before_list for the figures"):
        client.get("/figures")

    assert _figures(org_id) == 0


def test_the_sample_notes_the_first_list_of_each_workspace(site: ExtensionSite) -> None:
    site.enable("sample")
    extensions.loaded()
    init_db()
    from sample_extension.models import notes

    client, org_id = _owner("ada@example.org")

    assert client.get("/figures").json() == []
    assert client.get("/figures").json() == []
    with db_session() as session:
        kept = session.scalars(select(notes.c.body).where(notes.c.org_id == org_id)).all()
    assert kept == ["opened figures"]


def test_an_async_hook_stops_loading(site: ExtensionSite) -> None:
    site.enable("async_list")

    with pytest.raises(ExtensionError, match="sets before_list to an async or generator"):
        extensions.loaded()
