"""Neutral transactional email templates for community deployments.

An enabled extension may lay the mails out (``Extension.mail_layout``): it
receives the parts of a mail, escaped for HTML, and returns the HTML document.
The subject, the plain-text part and the texts themselves stay the community's.
"""

from dataclasses import dataclass
from html import escape

from sixsentences_server import extension_hooks


@dataclass(frozen=True)
class EmailAttachment:
    """One optional text attachment."""

    filename: str
    content: str
    subtype: str = "plain"


@dataclass(frozen=True)
class RenderedEmail:
    """Multipart-ready email content without transport credentials."""

    subject: str
    text: str
    html: str
    unsubscribe_url: str = ""
    one_click_url: str = ""
    attachments: tuple[EmailAttachment, ...] = ()


@dataclass(frozen=True)
class MailLayout:
    """The parts of one community mail that a layout arranges, each escaped for HTML.

    ``kind`` names the mail: ``password_reset``, ``signup_verification`` or
    ``voice_session``. The other parts are the community's texts, ready to be
    placed into HTML as they are.
    """

    kind: str
    title: str
    intro: str
    action_label: str
    action_url: str


def community_mail_layout(layout: MailLayout) -> str:
    """The community's HTML document for one mail."""
    return f"""<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width"></head>
<body style="font-family:system-ui,sans-serif;color:#102923;background:#f5f3ed;padding:24px">
<main style="max-width:620px;margin:auto;background:white;padding:32px;border-radius:16px">
<p style="letter-spacing:.08em">SIXSENTENCES_</p>
<h1>{layout.title}</h1>
<p>{layout.intro}</p>
<p><a href="{layout.action_url}">{layout.action_label}</a></p>
<hr><p style="color:#62716c">Sent by your SixSentences community deployment.</p>
</main></body></html>"""


def _layout(*, kind: str, title: str, intro: str, action_label: str, action_url: str) -> str:
    """The HTML of one mail: the layout an enabled extension provides, or the community's."""
    layout = MailLayout(
        kind=kind,
        title=escape(title),
        intro=escape(intro),
        action_label=escape(action_label),
        action_url=escape(action_url, quote=True),
    )
    provided = extension_hooks.mail_html(layout)
    return community_mail_layout(layout) if provided is None else provided


def password_reset_email(*, reset_url: str) -> RenderedEmail:
    """Render a password reset message."""

    subject = "Reset your SixSentences password"
    intro = "A password reset was requested for your research workspace."
    text = (
        f"{subject}\n\nThis link is valid for one hour:\n{reset_url}\n\n"
        "If you did not request this, ignore the message."
    )
    return RenderedEmail(
        subject,
        text,
        _layout(
            kind="password_reset",
            title="Reset your password",
            intro=intro,
            action_label="Choose a new password",
            action_url=reset_url,
        ),
    )


def signup_verification_email(*, first_name: str, verify_url: str) -> RenderedEmail:
    """Render the optional self-signup email verification message."""

    name = first_name.strip()
    welcome = f"Welcome, {name}." if name else "Welcome."
    subject = "Confirm your email for SixSentences"
    intro = f"{welcome} Confirm your email address to activate your research workspace."
    text = (
        f"{subject}\n\n{intro}\n\nConfirm your email:\n{verify_url}\n\n"
        "This link is valid for twenty four hours."
    )
    return RenderedEmail(
        subject,
        text,
        _layout(
            kind="signup_verification",
            title="Confirm your email",
            intro=intro,
            action_label="Confirm my email",
            action_url=verify_url,
        ),
    )


def voice_session_email(
    *,
    study_title: str,
    participant_label: str,
    duration_label: str,
    interview_url: str,
) -> RenderedEmail:
    """Render the researcher's completed-interview notification."""

    subject = f"New interview completed: {study_title}"
    intro = (
        f"{participant_label} finished an interview in {study_title} "
        f"({duration_label}). The transcript and analysis are ready for review."
    )
    text = f"{subject}\n\n{intro}\n\nReview: {interview_url}\n"
    return RenderedEmail(
        subject,
        text,
        _layout(
            kind="voice_session",
            title="A participant finished",
            intro=intro,
            action_label="Review the interview",
            action_url=interview_url,
        ),
    )
