"""The legal documents give the operator's part of every participant notice.

That part is the platform privacy notice the participant notice links and the
paragraph that opens its section on processing by SixSentences. The rest of each
notice stays the community's, which ``fixtures/participant_notice/community_notices.json``
holds as the unchanged community rendered it.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest
from extension_site import POINT_VARIANTS, SAMPLE, ExtensionSite
from fastapi.testclient import TestClient
from participant_fixtures import PARTICIPANT_INFORMATION
from sqlalchemy import select

from sixsentences_server import extensions
from sixsentences_server.api.app import create_app
from sixsentences_server.config import Settings
from sixsentences_server.core.db import SurveyResponseRow, db_session, init_db
from sixsentences_server.core.legal import CommunityLegalDocuments, ParticipantNotice
from sixsentences_server.core.study_participation import participant_notice
from sixsentences_server.extensions import ExtensionError

NOTICES = json.loads(
    (
        Path(__file__).parent / "fixtures" / "participant_notice" / "community_notices.json"
    ).read_text("utf-8")
)
STUDY_PRIVACY_URL = "https://study.example.org/privacy"
STUDY = {**PARTICIPANT_INFORMATION, "privacy_notice_url": STUDY_PRIVACY_URL}
PROCESSING_TITLES = ("Processing by SixSentences", "Verarbeitung durch SixSentences")


@pytest.fixture
def site(settings: Settings, extension_site: ExtensionSite) -> Iterator[ExtensionSite]:
    """The sample extension and the point variants, installed but not yet enabled."""
    del settings
    extension_site.install("sample-extension", SAMPLE)
    extension_site.install("point-variants", POINT_VARIANTS)
    yield extension_site


def _enable(site: ExtensionSite, *names: str) -> None:
    """Enable ``names`` and create every table."""
    site.enable(*names)
    extensions.loaded()
    init_db()


def _render(key: str) -> dict[str, Any]:
    """The notice ``key`` of the fixture, rendered by the code under test."""
    mode, language, variant = key.split(":")
    information = NOTICES["information"]
    if variant == "interests":
        information = {**information, "legal_basis": "legitimate_interests"}
    return participant_notice(
        information, mode=mode, language=language, recording=variant == "recording"
    )


def _processing(notice: dict[str, Any]) -> dict[str, Any]:
    """The notice's section on processing by SixSentences."""
    return next(section for section in notice["sections"] if section["title"] in PROCESSING_TITLES)


def _owner() -> TestClient:
    client = TestClient(create_app())
    created = client.post(
        "/auth/register",
        json={"email": "ada@example.org", "password": "StrongPass123!", "name": "Ada"},
    )
    assert created.status_code == 201, created.text
    client.headers["Authorization"] = f"Bearer {created.json()['token']}"
    return client


def _published_survey(owner: TestClient) -> str:
    created = owner.post(
        "/surveys",
        json={"title": "Workflow survey", "questions": [{"id": "q1", "title": "Why?"}]},
    )
    assert created.status_code == 201, created.text
    survey_id = str(created.json()["public_id"])
    published = owner.patch(
        f"/surveys/{survey_id}", json={"status": "live", "participant_information": STUDY}
    )
    assert published.status_code == 200, published.text
    return survey_id


def test_the_sample_changes_only_the_operators_part_of_each_notice(site: ExtensionSite) -> None:
    _enable(site, "sample")
    from sample_extension.identity import HOSTING, OPERATOR_PRIVACY_URL

    for key, community in NOTICES["notices"].items():
        language = key.split(":")[1]
        community_hosting = CommunityLegalDocuments().participant_notice(language, "").hosting
        expected = deepcopy(community)
        expected["platform_privacy_url"] = OPERATOR_PRIVACY_URL
        section = _processing(expected)
        assert section["body"].startswith(community_hosting), key
        section["body"] = HOSTING[language] + section["body"][len(community_hosting) :]

        assert _render(key) == expected, key


def test_a_survey_participant_consents_to_the_operators_part(site: ExtensionSite) -> None:
    _enable(site, "sample")
    from sample_extension.identity import HOSTING, OPERATOR_PRIVACY_URL

    survey_id = _published_survey(_owner())
    public = TestClient(create_app())
    shown = public.get(f"/public/surveys/{survey_id}").json()
    answered = public.post(
        f"/public/surveys/{survey_id}/responses",
        json={
            "answers": {"q1": "Because."},
            "consent": True,
            "participant_information_fingerprint": shown["participant_information_fingerprint"],
        },
    )

    notice = shown["participant_notice"]
    assert (notice["privacy_notice_url"], notice["platform_privacy_url"]) == (
        STUDY_PRIVACY_URL,
        OPERATOR_PRIVACY_URL,
    )
    assert _processing(notice)["body"].startswith(HOSTING["en"])
    assert answered.status_code == 201, answered.text
    with db_session() as session:
        snapshot = session.scalar(select(SurveyResponseRow.participant_information_snapshot))
    assert snapshot is not None and snapshot["surface"]["notice"] == notice


def test_an_interview_participant_sees_the_operators_part(site: ExtensionSite) -> None:
    _enable(site, "sample")
    from sample_extension.identity import HOSTING, OPERATOR_PRIVACY_URL

    owner = _owner()
    study = owner.post("/voice/studies", json={"title": "Onboarding", "language": "de"}).json()
    prepared = owner.patch(
        f"/voice/studies/{study['id']}",
        json={
            "consent_text": "The research team studies onboarding with an AI interviewer.",
            "contact_line": "Questions: research@example.org",
            "participant_information": STUDY,
        },
    )
    assert prepared.status_code == 200, prepared.text
    approved = owner.patch(f"/voice/studies/{study['id']}", json={"participant_information": STUDY})
    assert approved.json()["participant_information_ready"] is True, approved.text
    invite = owner.post(f"/voice/studies/{study['id']}/invites", json={}).json()

    shown = TestClient(create_app()).get(f"/public/talk/{invite['id']}").json()

    notice = shown["participant_notices"]["text"]
    assert (notice["privacy_notice_url"], notice["platform_privacy_url"]) == (
        STUDY_PRIVACY_URL,
        OPERATOR_PRIVACY_URL,
    )
    assert _processing(notice)["body"].startswith(HOSTING["de"])


@pytest.mark.parametrize(
    ("variant", "message"),
    [
        ("failing_notice", "'failing_notice' failed in participant_notice: the notice is broken"),
        ("vague_notice", "'vague_notice' answered dict from participant_notice, not Participant"),
        ("unsafe_notice", "'unsafe_notice' link a participant privacy notice that is not an HTTPS"),
    ],
)
def test_a_notice_without_the_operators_part_is_not_shown(
    site: ExtensionSite, variant: str, message: str
) -> None:
    _enable(site)
    survey_id = _published_survey(_owner())
    _enable(site, variant)

    shown = TestClient(create_app(), raise_server_exceptions=False).get(
        f"/public/surveys/{survey_id}"
    )

    assert shown.status_code == 500
    assert "participant_notice" not in shown.text
    with pytest.raises(ExtensionError, match=message):
        participant_notice(STUDY, mode="survey")


def test_an_async_participant_notice_stops_loading(site: ExtensionSite) -> None:
    site.enable("async_notice")

    with pytest.raises(ExtensionError, match="sets legal_documents.participant_notice to an async"):
        extensions.loaded()


def test_the_operators_part_holds_text() -> None:
    with pytest.raises(ValueError, match="hosting paragraph of a participant notice is empty"):
        ParticipantNotice(privacy_url="", hosting="  ")
    with pytest.raises(TypeError, match="privacy URL and hosting as text"):
        ParticipantNotice(privacy_url=None, hosting="Stored in the EU.")  # type: ignore[arg-type]
