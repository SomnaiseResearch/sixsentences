"""Text that SQLite stores and PostgreSQL refuses, sent through the API.

PostgreSQL text cannot hold a NUL character and enforces the length of a
VARCHAR column; SQLite does neither. These requests failed with HTTP 500 on
PostgreSQL only.
"""

import base64
from io import BytesIO

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from pypdf import PdfWriter

from sixsentences_server.api.app import create_app
from sixsentences_server.config import Settings
from sixsentences_server.core.db import DocumentRow, Project, WorkRow, db_session

PASSWORD = "StrongPass123!"


def _client() -> TestClient:
    client = TestClient(create_app())
    response = client.post(
        "/auth/register",
        json={
            "email": "text@example.org",
            "password": PASSWORD,
            "org_name": "Text lab",
            "name": "Text Owner",
        },
    )
    assert response.status_code == 201, response.text
    client.headers["Authorization"] = f"Bearer {response.json()['token']}"
    return client


def test_a_nul_character_in_a_lookup_is_an_unknown_account(settings: Settings) -> None:
    client = _client()

    response = client.post(
        "/auth/login", json={"email": "nobody\u0000@example.org", "password": PASSWORD}
    )

    assert response.status_code == 401


def test_a_nul_character_in_request_text_is_not_kept(settings: Settings) -> None:
    client = _client()

    created = client.post("/projects", json={"name": "Lab\u0000Notes"})

    assert created.status_code == 200, created.text
    with db_session() as session:
        project = session.get(Project, created.json()["id"])
        assert project is not None
        assert project.name.replace("\x00", "") == "LabNotes"


def test_a_pdf_title_with_nul_characters_is_saved(settings: Settings) -> None:
    client = _client()
    writer = PdfWriter()
    writer.add_blank_page(width=612, height=792)
    writer.add_metadata({"/Title": "Locking\x00 rules for paper captures"})
    pdf = BytesIO()
    writer.write(pdf)

    uploaded = client.post(
        "/orgs/current/documents",
        json={"filename": "rules.pdf", "content_base64": base64.b64encode(pdf.getvalue()).decode()},
    )

    assert uploaded.status_code == 201, uploaded.text
    with db_session() as session:
        document = session.get(DocumentRow, uploaded.json()["id"])
        assert document is not None
        work = session.get(WorkRow, document.work_id)
        assert work is not None
        assert work.title.replace("\x00", "") == "Locking rules for paper captures"


def test_a_photo_with_a_long_file_name_is_uploaded(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "sixsentences_server.acquisition.upload.transcribe_image",
        lambda _content, **_kwargs: "A photographed whiteboard from the methods meeting.",
    )
    client = _client()
    photo = BytesIO()
    Image.new("RGB", (60, 80), "white").save(photo, format="JPEG")
    filename = "Whiteboard after the methods meeting, second session, wide angle shot.jpg"

    uploaded = client.post(
        "/orgs/current/documents",
        json={"filename": filename, "content_base64": base64.b64encode(photo.getvalue()).decode()},
    )

    assert len(filename) > 64
    assert uploaded.status_code == 201, uploaded.text


def test_a_dataset_named_after_a_long_file_name_is_uploaded(settings: Settings) -> None:
    client = _client()
    filename = (
        f"{('outcomes of the screening workflow across all participating sites ' * 4)[:242]}.csv"
    )

    uploaded = client.post(
        "/datasets",
        json={
            "filename": filename,
            "content_base64": base64.b64encode(b"group,recall\nA,0.91\nB,0.87\n").decode(),
        },
    )

    assert len(filename) > 240
    assert uploaded.status_code in {200, 201}, uploaded.text
    assert filename.startswith(uploaded.json()["name"][:200])


def test_a_workspace_named_after_a_long_email_address_is_registered(settings: Settings) -> None:
    client = TestClient(create_app())
    email = f"{'research.assistant.of.the.screening.automation.group.' * 4}x@example.org"

    response = client.post(
        "/auth/register", json={"email": email, "password": PASSWORD, "name": "Long Address"}
    )

    assert len(f"{email}'s org") > 200
    assert response.status_code == 201, response.text


def test_a_human_screening_decision_fits_its_columns(settings: Settings, corpus: object) -> None:
    client = TestClient(create_app())
    email = f"{'reviewer.of.the.screening.automation.group.' * 5}x@example.org"
    registered = client.post(
        "/auth/register", json={"email": email, "password": PASSWORD, "name": "Long Address"}
    )
    assert registered.status_code == 201, registered.text
    client.headers["Authorization"] = f"Bearer {registered.json()['token']}"
    project = client.post("/projects", json={"name": "screening"}).json()
    run_id = client.post(
        f"/projects/{project['id']}/runs",
        json={"question": "transformers", "query": "transformer", "screen": True},
    ).json()["id"]

    refused = client.post(
        f"/runs/{run_id}/decisions", json=[{"work_id": "W" * 60, "verdict": "include"}]
    )
    accepted = client.post(
        f"/runs/{run_id}/decisions", json=[{"work_id": "W1", "verdict": "include"}]
    )

    assert len(f"human:{email}") > 200
    assert refused.status_code == 422
    assert accepted.status_code == 201, accepted.text
