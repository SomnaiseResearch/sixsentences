"""Identity hooks of the sample extension: signup, sign-in, new and confirmed accounts,
account fields and legal documents."""

import hmac
from datetime import UTC, datetime
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import func, insert, select
from sqlalchemy.orm import Session

from sixsentences_server.extension_api import (
    CommunityLegalDocuments,
    LegalVersions,
    ParticipantNotice,
    SignupAttempt,
    SignupDecision,
    User,
)

from .models import accounts, notes

BLOCKED_DOMAIN = "@blocked.example"
INVITATION_HEADER = "x-sample-invitation"
VERSIONS = LegalVersions(
    terms="sample-terms-2",
    privacy="sample-privacy-2",
    agreement="sample-agreement-2",
    agreement_document_id="sample_agreement",
    age="sample-age-16",
    marketing="sample-updates-1",
)
TERMS = "Sample terms, version 2.\n1. Use the sample with care.\n"
AGREEMENT = "Sample processing agreement, version 2.\n1. The operator processes on request.\n"
PRIVACY = "Sample privacy notice, version 2.\nWe keep notes and contact entries.\n"
OPERATOR_PRIVACY_URL = "https://operator.example/privacy"
HOSTING = {
    "de": (
        "Der Beispielbetreiber speichert Antworten und Studieninhalte für das Forschungsteam "
        "in seinem eigenen Rechenzentrum in der EU. Verschlüsselte Sicherungen laufen nach 30 "
        "Tagen ab. Ein Löschjournal verhindert, dass gelöschte Daten unbemerkt "
        "wiederhergestellt werden."
    ),
    "en": (
        "The sample operator stores responses and study content for the research team in its "
        "own data centre in the EU. Encrypted backups expire after 30 days. An erasure journal "
        "keeps deleted data from being restored unnoticed."
    ),
}


class SampleSettings(BaseSettings):
    """The extension's own settings, read from ``SIX_SAMPLE_*`` variables."""

    model_config = SettingsConfigDict(env_prefix="SIX_SAMPLE_", extra="ignore")

    signup_paused: bool = False
    invitation: str = ""


def signup_open(session: Session) -> bool:
    """Public signup pauses while ``SIX_SAMPLE_SIGNUP_PAUSED`` is set."""
    return not SampleSettings().signup_paused


def signup_gate(session: Session, attempt: SignupAttempt) -> SignupDecision:
    """Refuse one domain; admit invited attempts even while public signup is closed."""
    if attempt.email.endswith(BLOCKED_DOMAIN):
        return SignupDecision.DENY
    invitation = SampleSettings().invitation
    offered = attempt.headers.get(INVITATION_HEADER, "")
    if invitation and hmac.compare_digest(offered.encode(), invitation.encode()):
        return SignupDecision.ALLOW
    return SignupDecision.DEFER


def account_created(session: Session, user: User, origin: str) -> None:
    """Keep where the account came from; its access may later be given an end."""
    session.execute(insert(accounts).values(user_id=user.id, origin=origin))


def account_confirmed(session: Session, user: User) -> None:
    """Welcome an account in its workspace once its address is confirmed."""
    session.execute(insert(notes).values(org_id=user.org_id, body=f"welcome account {user.id}"))


def login_allowed(session: Session, user: User) -> bool:
    """Refuse an account whose access ended."""
    expires_at = session.scalar(select(accounts.c.expires_at).where(accounts.c.user_id == user.id))
    if expires_at is None:
        return True
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=UTC)
    return bool(expires_at > datetime.now(UTC))


def account_fields(session: Session, user: User) -> dict[str, int]:
    """How many notes the account's workspace holds."""
    count = session.scalar(
        select(func.count()).select_from(notes).where(notes.c.org_id == user.org_id)
    )
    return {"sample_note_count": int(count or 0)}


class SampleLegalDocuments(CommunityLegalDocuments):
    """Documents stored with their full text, with declarations in German or English, and the
    operator's privacy notice and hosting in every participant notice."""

    def versions(self) -> LegalVersions:
        return VERSIONS

    def acceptance(self, user: User, kind: Literal["terms", "agreement"]) -> tuple[str, str]:
        version = VERSIONS.terms if kind == "terms" else VERSIONS.agreement
        name = {"terms": ("Nutzungsbedingungen", "terms"), "agreement": ("AVV", "agreement")}
        german, english = name[kind]
        declaration = (
            f"Ich akzeptiere die {german} in der Fassung {version}."
            if user.language == "de"
            else f"I accept the sample {english} version {version}."
        )
        return declaration, TERMS if kind == "terms" else AGREEMENT

    def privacy_notice(self, user: User) -> tuple[str, str]:
        return "Sample privacy notice made available; not consent.", PRIVACY

    def age_declaration(self, user: User) -> str:
        if user.language == "de":
            return "Ich bestätige, dass ich mindestens 16 Jahre alt bin."
        return "I confirm that I am at least 16 years old."

    def marketing_declaration(self, user: User) -> str:
        return "Send me occasional news about the sample extension."

    def participant_notice(
        self, language: Literal["de", "en"], study_privacy_url: str
    ) -> ParticipantNotice:
        return ParticipantNotice(privacy_url=OPERATOR_PRIVACY_URL, hosting=HOSTING[language])
