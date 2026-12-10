"""An extension lays community mails out without changing their texts."""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator
from email.message import EmailMessage
from pathlib import Path
from typing import Any

import pytest
from extension_site import POINT_VARIANTS, SAMPLE, ExtensionSite
from fastapi.testclient import TestClient

from sixsentences_server import extensions
from sixsentences_server.api.app import create_app
from sixsentences_server.config import Settings
from sixsentences_server.core.auth import provision_owner
from sixsentences_server.core.db import db_session
from sixsentences_server.extensions import ExtensionError
from sixsentences_server.mail.templates import (
    MailLayout,
    community_mail_layout,
    password_reset_email,
    signup_verification_email,
    voice_session_email,
)

MAILS = json.loads(
    (Path(__file__).parent / "fixtures" / "mail" / "community_mails.json").read_text("utf-8")
)


@pytest.fixture
def site(settings: Settings, extension_site: ExtensionSite) -> Iterator[ExtensionSite]:
    """The sample extension and the point variants, installed but not yet enabled."""
    del settings
    extension_site.install("sample-extension", SAMPLE)
    extension_site.install("point-variants", POINT_VARIANTS)
    yield extension_site


def _rendered() -> dict[str, Any]:
    """The pinned mails, rendered with the inputs the fixture was rendered with."""
    return {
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


def test_the_sample_frames_the_community_texts(site: ExtensionSite) -> None:
    site.enable("sample")
    extensions.loaded()

    rendered = _rendered()

    for name, mail in rendered.items():
        pinned = MAILS[name]
        assert (mail.subject, mail.text) == (pinned["subject"], pinned["text"]), name
        assert mail.html != pinned["html"]
        assert mail.html.startswith("<!doctype html>")
        assert "Sent by the sample extension." in mail.html
        assert "SIXSENTENCES_" not in mail.html
    assert "<strong>SAMPLE</strong> / Account" in rendered["password_reset"].html
    assert "<strong>SAMPLE</strong> / Studies" in rendered["voice_session"].html
    assert (
        '<a href="https://app.example/reset?token=t0k&amp;next=&lt;b&gt;&quot;x&quot;">'
        "Choose a new password</a>" in rendered["password_reset"].html
    )
    assert "Welcome, Ada &amp; &lt;Bob&gt;." in rendered["signup_verification"].html


def test_the_layout_receives_every_part_escaped(
    site: ExtensionSite, monkeypatch: pytest.MonkeyPatch
) -> None:
    received: list[MailLayout] = []

    def keep(layout: MailLayout) -> str:
        received.append(layout)
        return community_mail_layout(layout)

    site.enable("sample")
    from sample_extension import mail

    monkeypatch.setattr(mail, "mail_layout", keep)
    rendered = _rendered()

    assert [layout.kind for layout in received] == [
        "password_reset",
        "signup_verification",
        "signup_verification",
        "voice_session",
    ]
    assert received[0].action_url == (
        "https://app.example/reset?token=t0k&amp;next=&lt;b&gt;&quot;x&quot;"
    )
    assert received[3].intro.startswith("Participant &quot;7&quot; finished an interview in ")
    assert {name: mail.html for name, mail in rendered.items()} == {
        name: pinned["html"] for name, pinned in MAILS.items()
    }


@pytest.mark.parametrize(
    ("variant", "logged"),
    [
        ("failing_mail_layout", "failed (RuntimeError)"),
        ("vague_mail_layout", "answered bytes"),
        ("lossy_mail_layout", "leaves out action_label, action_url"),
    ],
)
def test_a_layout_that_fails_gives_the_community_layout(
    site: ExtensionSite, caplog: pytest.LogCaptureFixture, variant: str, logged: str
) -> None:
    site.enable(variant)
    extensions.loaded()

    with caplog.at_level(logging.ERROR, logger="sixsentences_server.extension_hooks"):
        rendered = _rendered()

    as_stored = {
        name: {"subject": mail.subject, "text": mail.text, "html": mail.html}
        for name, mail in rendered.items()
    }
    assert as_stored == {
        name: {key: pinned[key] for key in ("subject", "text", "html")}
        for name, pinned in MAILS.items()
    }
    assert {record.getMessage() for record in caplog.records} == {
        f"the mail layout of extension {variant!r} {logged}; the community layout is used"
    }
    assert "app.example" not in caplog.text and "broken" not in caplog.text


class _Relay:
    """Stands in for the SMTP relay and keeps what it was handed."""

    sent: list[EmailMessage] = []

    def __init__(self, host: str, port: int, timeout: float) -> None:
        del host, port, timeout

    def __enter__(self) -> _Relay:
        return self

    def __exit__(self, *_: object) -> None:
        return None

    def ehlo(self) -> None:
        return None

    def send_message(self, message: EmailMessage) -> None:
        _Relay.sent.append(message)


def test_a_sent_mail_carries_the_layout(
    site: ExtensionSite, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    site.enable("sample")
    extensions.loaded()
    settings.smtp_host = "relay.example"
    settings.smtp_starttls = False
    monkeypatch.setattr("sixsentences_server.mail.service.smtplib.SMTP", _Relay)
    _Relay.sent = []
    client = TestClient(create_app())
    with db_session() as session:
        provision_owner(session, "ada@example.org", "StrongPass123!", "Lab")

    answer = client.post("/auth/forgot", json={"email": "ada@example.org"})

    assert answer.status_code == 200
    [message] = _Relay.sent
    html = message.get_body(("html",))
    text = message.get_body(("plain",))
    assert html is not None and text is not None
    assert "Sent by the sample extension." in html.get_content()
    assert "/reset?token=" in html.get_content()
    assert "Sent by the sample extension." not in text.get_content()
    assert message["Subject"] == "Reset your SixSentences password"


@pytest.mark.parametrize(
    ("names", "message"),
    [
        (
            ("sample", "lossy_mail_layout"),
            "extensions 'sample', 'lossy_mail_layout' all provide the mail layout",
        ),
        (("async_mail_layout",), "sets mail_layout to an async or generator function"),
    ],
)
def test_a_layout_of_the_wrong_shape_stops_loading(
    site: ExtensionSite, names: tuple[str, ...], message: str
) -> None:
    site.enable(*names)

    with pytest.raises(ExtensionError, match=message):
        extensions.loaded()
