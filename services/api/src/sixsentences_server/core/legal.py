"""Operator-owned account notices for a self-hosted community deployment.

The project does not ship SixSentences hosted terms, controller identities or
data-processing agreements. Account notice enforcement is disabled by default.
An operator that enables it must publish and version its own documents.
Participant information and study consent are handled separately by the study
participation subsystem and remain mandatory for voice-derived processing.

One provider describes the documents: an enabled extension that sets
``legal_documents``, or ``CommunityLegalDocuments``. The community versions are
``SIX_TERMS_VERSION``, ``SIX_PRIVACY_VERSION`` and ``SIX_DPA_VERSION``, the values
the web build shows, and fall back to the defaults below when they are unset. The
provider also gives the operator's part of every participant notice.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal, Protocol, runtime_checkable
from urllib.parse import urlsplit

from sqlalchemy import select
from sqlalchemy.orm import object_session

from sixsentences_server import extensions
from sixsentences_server.config import get_settings
from sixsentences_server.core.db import User, UserLegalEventRow
from sixsentences_server.extensions import ExtensionError

DEFAULT_TERMS_VERSION = "community-operator-v1"
DEFAULT_PRIVACY_VERSION = "community-operator-v1"
DEFAULT_DPA_VERSION = "community-operator-v1"
_STORED_LENGTH = 32
_FIXED_DOCUMENT_IDS = frozenset({"terms", "privacy", "minimum_age", "marketing"})


class LegalAcceptanceError(ValueError):
    """Raised when an enabled operator notice gate is incomplete."""


@dataclass(frozen=True)
class LegalVersions:
    """The current version of every account notice and the agreement's document id.

    Each value is stored in a 32-character column. ``marketing`` is the version
    of the optional marketing consent; None means signup never records one.
    """

    terms: str
    privacy: str
    agreement: str
    agreement_document_id: str = "operator_agreement"
    age: str = "operator-age-v1"
    marketing: str | None = None

    def __post_init__(self) -> None:
        for name in ("terms", "privacy", "agreement", "agreement_document_id", "age"):
            _check_stored(name, getattr(self, name))
        if self.marketing is not None:
            _check_stored("marketing", self.marketing)
        if self.agreement_document_id in _FIXED_DOCUMENT_IDS:
            raise ValueError(
                f"the agreement cannot use the document id {self.agreement_document_id!r}, "
                "which another notice records"
            )


@dataclass(frozen=True)
class ParticipantNotice:
    """The operator's part of a participant notice, in the notice's language.

    ``privacy_url`` is the platform privacy notice the participant notice links,
    empty for none; ``hosting`` opens the notice's section on processing by
    SixSentences and says who stores responses and study content, where, and
    how backups and erasures are handled. Both are shown to participants and
    part of the fingerprint their consent is recorded with.
    """

    privacy_url: str
    hosting: str

    def __post_init__(self) -> None:
        if not isinstance(self.privacy_url, str) or not isinstance(self.hosting, str):
            raise TypeError("a participant notice holds its privacy URL and hosting as text")
        if not self.hosting.strip():
            raise ValueError("the hosting paragraph of a participant notice is empty")


_COMMUNITY_HOSTING = {
    "de": (
        "Der Betreiber dieser SixSentences-Instanz speichert Antworten und Studieninhalte für "
        "das Forschungsteam. Das Forschungsteam muss Speicherort, Unterauftragnehmer, "
        "Sicherungen und Löschfristen in seiner verlinkten Datenschutzerklärung vollständig und "
        "aktuell beschreiben. Eine Fristangabe allein bewirkt keine automatische Löschung."
    ),
    "en": (
        "The operator of this SixSentences instance stores responses and study content for the "
        "research team. The research team must describe storage locations, subprocessors, "
        "backups and deletion schedules completely and accurately in its linked privacy notice. "
        "Entering a retention period does not itself schedule automatic deletion."
    ),
}


@runtime_checkable
class LegalDocuments(Protocol):
    """The account notices a deployment records: versions, declarations and content.

    ``acceptance`` and ``privacy_notice`` return the declaration the account
    makes and the full document content stored with it; the SHA-256 of that
    content is stored too. Declarations may follow ``user.language``.
    """

    def versions(self) -> LegalVersions: ...

    def acceptance(self, user: User, kind: Literal["terms", "agreement"]) -> tuple[str, str]: ...

    def privacy_notice(self, user: User) -> tuple[str, str]: ...

    def age_declaration(self, user: User) -> str: ...

    def marketing_declaration(self, user: User) -> str: ...

    def participant_notice(
        self, language: Literal["de", "en"], study_privacy_url: str
    ) -> ParticipantNotice: ...


class CommunityLegalDocuments:
    """Operator-provided documents, recorded by version without their content."""

    def versions(self) -> LegalVersions:
        settings = get_settings()
        return LegalVersions(
            terms=settings.terms_version or DEFAULT_TERMS_VERSION,
            privacy=settings.privacy_version or DEFAULT_PRIVACY_VERSION,
            agreement=settings.dpa_version or DEFAULT_DPA_VERSION,
        )

    def acceptance(self, user: User, kind: Literal["terms", "agreement"]) -> tuple[str, str]:
        versions = self.versions()
        if kind == "terms":
            return (f"Accepted operator-provided terms version {versions.terms}.", "")
        return (
            f"Accepted operator-provided {versions.agreement_document_id} "
            f"version {versions.agreement}.",
            "",
        )

    def privacy_notice(self, user: User) -> tuple[str, str]:
        return (
            "Operator privacy information made available; this is not consent.",
            f"{get_settings().site_url.rstrip('/')}/privacy",
        )

    def age_declaration(self, user: User) -> str:
        return "I confirm that I meet this deployment's minimum account age."

    def marketing_declaration(self, user: User) -> str:
        raise LegalAcceptanceError("This deployment records no marketing consent.")

    def participant_notice(
        self, language: Literal["de", "en"], study_privacy_url: str
    ) -> ParticipantNotice:
        """The study's own privacy notice, and a paragraph that leaves hosting to it."""
        return ParticipantNotice(
            privacy_url=study_privacy_url, hosting=_COMMUNITY_HOSTING[language]
        )


_COMMUNITY_DOCUMENTS = CommunityLegalDocuments()


def legal_documents() -> LegalDocuments:
    """The documents of the enabled extension that provides them, or the community's."""
    provided = extensions.legal_documents()
    return _COMMUNITY_DOCUMENTS if provided is None else provided


def participant_disclosure(
    language: Literal["de", "en"], study_privacy_url: str
) -> ParticipantNotice:
    """The operator's part of a participant notice, from the enabled provider or the community.

    An extension's provider that raises, answers something other than a
    ``ParticipantNotice`` or links a privacy notice outside HTTPS stops the notice
    with an ``ExtensionError`` that names the extension, so no participant sees or
    consents to a notice without the operator's part.
    """
    for extension in extensions.loaded():
        if extension.legal_documents is not None:
            return _checked_disclosure(
                extension.name, extension.legal_documents, language, study_privacy_url
            )
    return _COMMUNITY_DOCUMENTS.participant_notice(language, study_privacy_url)


def _checked_disclosure(
    name: str, provider: LegalDocuments, language: Literal["de", "en"], study_privacy_url: str
) -> ParticipantNotice:
    """Ask one extension's provider for the operator's part and check the answer."""
    try:
        answer: object = provider.participant_notice(language, study_privacy_url)
    except Exception as exc:
        raise ExtensionError(
            f"the legal documents of extension {name!r} failed in participant_notice: {exc}"
        ) from exc
    if not isinstance(answer, ParticipantNotice):
        raise ExtensionError(
            f"the legal documents of extension {name!r} answered {type(answer).__name__} "
            "from participant_notice, not ParticipantNotice"
        )
    if answer.privacy_url and not _https_url(answer.privacy_url):
        raise ExtensionError(
            f"the legal documents of extension {name!r} link a participant privacy notice "
            "that is not an HTTPS address"
        )
    return answer


def _https_url(value: str) -> bool:
    """Whether ``value`` is an absolute HTTPS address without credentials or spaces."""
    try:
        parsed = urlsplit(value)
    except ValueError:
        return False
    return (
        parsed.scheme == "https"
        and bool(parsed.hostname)
        and not parsed.username
        and not parsed.password
        and not any(character.isspace() for character in value)
    )


def legal_versions() -> LegalVersions:
    """The current versions of the account notices."""
    versions = legal_documents().versions()
    if not isinstance(versions, LegalVersions):
        raise TypeError(f"the legal documents returned {versions!r} instead of LegalVersions")
    return versions


def validate_signup_acceptance(
    *,
    age_requirement_confirmed: bool,
    terms_accepted: bool,
    terms_version: str,
    privacy_acknowledged: bool,
    privacy_version: str,
    dpa_accepted: bool,
    dpa_version: str,
) -> None:
    """Validate the generic operator-owned account notice contract."""
    del privacy_acknowledged
    versions = legal_versions()
    if not age_requirement_confirmed:
        raise LegalAcceptanceError("Confirm the deployment's minimum account age.")
    if not terms_accepted or terms_version != versions.terms:
        raise LegalAcceptanceError("Accept the current operator terms.")
    if privacy_version != versions.privacy:
        raise LegalAcceptanceError("Open the current operator privacy notice.")
    if dpa_accepted and dpa_version != versions.agreement:
        raise LegalAcceptanceError("Use the current operator agreement version.")


def legal_reaccept_required(user: User) -> bool:
    """Return whether the enabled generic account-notice gate needs action."""
    if not get_settings().enforce_legal_acceptance:
        return False
    required = legal_requirements(user)
    return required["age"] or required["terms"] or required["dpa"]


def latest_confirmed_controller_name(user: User) -> str | None:
    """Return the latest explicit operator-agreement controller declaration."""
    session = object_session(user)
    if session is None or user.role != "owner":
        return None
    name = session.scalar(
        select(UserLegalEventRow.controller_name)
        .where(
            UserLegalEventRow.org_id == user.org_id,
            UserLegalEventRow.document_id == legal_versions().agreement_document_id,
            UserLegalEventRow.event_kind == "contract_accepted",
            UserLegalEventRow.actor_role == "owner",
        )
        .order_by(UserLegalEventRow.created_at.desc(), UserLegalEventRow.id.desc())
        .limit(1)
    )
    confirmed = (name or "").strip()
    return confirmed if len(confirmed) >= 2 else None


def legal_requirements(user: User) -> dict[str, bool]:
    """Resolve generic account declarations without asserting hosted roles."""
    if not get_settings().enforce_legal_acceptance:
        return {
            "age": False,
            "terms": False,
            "dpa": False,
            "dpa_can_accept": user.role == "owner",
            "privacy": False,
        }
    versions = legal_versions()
    session = object_session(user)
    agreement = None
    if session is not None:
        agreement = session.scalar(
            select(UserLegalEventRow.id)
            .where(
                UserLegalEventRow.org_id == user.org_id,
                UserLegalEventRow.document_id == versions.agreement_document_id,
                UserLegalEventRow.version == versions.agreement,
                UserLegalEventRow.event_kind == "contract_accepted",
                UserLegalEventRow.actor_role == "owner",
            )
            .limit(1)
        )
    return {
        "age": user.age_requirement_confirmed_at is None,
        "terms": user.terms_version != versions.terms,
        "dpa": agreement is None,
        "dpa_can_accept": user.role == "owner",
        "privacy": user.privacy_version != versions.privacy,
    }


def append_legal_event(
    user: User,
    *,
    document_id: str,
    version: str,
    event_kind: str,
    declaration: str,
    document_content: str = "",
    controller_name: str = "",
    timestamp: datetime | None = None,
) -> None:
    """Store a minimal account-notice event in the active transaction."""
    session = object_session(user)
    if session is None:
        raise LegalAcceptanceError("Account declarations require an active transaction.")
    session.add(
        UserLegalEventRow(
            user_id=user.id,
            org_id=user.org_id,
            document_id=document_id,
            version=version,
            event_kind=event_kind,
            language=user.language or "en",
            declaration=declaration,
            document_content=document_content,
            content_sha256=hashlib.sha256(document_content.encode("utf-8")).hexdigest(),
            controller_name=controller_name,
            actor_role=user.role,
            created_at=timestamp or datetime.now(UTC),
        )
    )


def record_contract_acceptance(
    user: User,
    kind: str,
    *,
    controller_name: str = "",
    timestamp: datetime | None = None,
    versions: LegalVersions | None = None,
) -> None:
    """Record acceptance with the declaration and content the legal documents give.

    ``versions`` is the snapshot the request was checked against; without it the
    current versions are read.
    """
    if kind not in {"terms", "dpa"}:
        raise LegalAcceptanceError(f"Unsupported operator document: {kind}")
    versions = versions or legal_versions()
    if kind == "terms":
        document_id, version = "terms", versions.terms
        declaration, content = _statement(legal_documents().acceptance(user, "terms"))
    else:
        document_id, version = versions.agreement_document_id, versions.agreement
        declaration, content = _statement(legal_documents().acceptance(user, "agreement"))
    append_legal_event(
        user,
        document_id=document_id,
        version=version,
        event_kind="contract_accepted",
        declaration=declaration,
        document_content=content,
        controller_name=controller_name,
        timestamp=timestamp,
    )


def record_privacy_notice(
    user: User, *, timestamp: datetime | None = None, versions: LegalVersions | None = None
) -> None:
    """Record presentation of the operator's notice without claiming consent."""
    timestamp = timestamp or datetime.now(UTC)
    version = (versions or legal_versions()).privacy
    if user.privacy_version == version:
        return
    declaration, content = _statement(legal_documents().privacy_notice(user))
    append_legal_event(
        user,
        document_id="privacy",
        version=version,
        event_kind="notice_presented",
        declaration=declaration,
        document_content=content,
        timestamp=timestamp,
    )
    user.privacy_version = version
    user.privacy_acknowledged_at = timestamp


def record_age_confirmation(
    user: User, *, timestamp: datetime | None = None, versions: LegalVersions | None = None
) -> None:
    """Record the operator-configured minimum-age confirmation once."""
    if user.age_requirement_confirmed_at is not None:
        return
    timestamp = timestamp or datetime.now(UTC)
    append_legal_event(
        user,
        document_id="minimum_age",
        version=(versions or legal_versions()).age,
        event_kind="age_confirmed",
        declaration=_declaration(legal_documents().age_declaration(user)),
        timestamp=timestamp,
    )
    user.age_requirement_confirmed_at = timestamp


def record_signup_acceptance(
    user: User,
    *,
    terms_version: str,
    privacy_version: str,
    dpa_version: str,
    marketing_consent: bool,
    accepted_at: datetime | None = None,
) -> None:
    """Persist enabled account notices and, if the documents ask for it, marketing consent."""
    del dpa_version
    timestamp = accepted_at or datetime.now(UTC)
    versions = legal_versions()
    record_age_confirmation(user, timestamp=timestamp, versions=versions)
    record_contract_acceptance(user, "terms", timestamp=timestamp, versions=versions)
    record_privacy_notice(user, timestamp=timestamp, versions=versions)
    user.terms_version = terms_version
    user.terms_accepted_at = timestamp
    user.privacy_version = privacy_version
    marketing = versions.marketing
    if marketing is None or not marketing_consent:
        return
    append_legal_event(
        user,
        document_id="marketing",
        version=marketing,
        event_kind="consent_granted",
        declaration=_declaration(legal_documents().marketing_declaration(user)),
        timestamp=timestamp,
    )
    user.marketing_consent = True
    user.marketing_consent_version = marketing
    user.marketing_consent_at = timestamp


def _check_stored(name: str, value: object) -> None:
    """Refuse a version or document id the account columns could not store as given."""
    if (
        not isinstance(value, str)
        or not value
        or value != value.strip()
        or len(value) > _STORED_LENGTH
        or any(ord(character) < 32 or ord(character) == 127 for character in value)
    ):
        raise ValueError(
            f"legal {name} {value!r} must be 1 to {_STORED_LENGTH} printable characters "
            "without surrounding spaces"
        )


def _declaration(value: object) -> str:
    """A declaration the legal documents gave; evidence without its text is refused."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"the legal documents gave {value!r} as a declaration")
    return value


def _statement(value: object) -> tuple[str, str]:
    """A (declaration, content) pair the legal documents gave."""
    if not isinstance(value, tuple) or len(value) != 2 or not isinstance(value[1], str):
        raise ValueError(f"the legal documents gave {value!r} instead of (declaration, content)")
    return _declaration(value[0]), value[1]
