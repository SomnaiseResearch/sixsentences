"""Extensions for the hook tests: one whose hooks keep every community decision, and
several whose hooks fail, collide or answer the wrong shape in one way each.
"""

from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.orm import Session

from sixsentences_server.extension_api import (
    CommunityLegalDocuments,
    ErasureEvent,
    ErasureSubject,
    Extension,
    LegalVersions,
    Settings,
    SignupAttempt,
    SignupDecision,
    User,
)

ATTEMPTS: list[SignupAttempt] = []


def _raise(*_: object) -> Any:
    raise RuntimeError("the hook is broken")


def neutral() -> Extension:
    """Sets every hook to an answer that keeps the community decision."""
    return Extension(
        name="neutral",
        signup_open=lambda session: True,
        signup_gate=lambda session, attempt: SignupDecision.DEFER,
        account_fields=lambda session, user: {},
        legal_documents=CommunityLegalDocuments(),
        erasure_blockers=lambda session, user, org: (),
        before_erasure=lambda session, scope, identifier: None,
        export_tables=lambda session, user: {},
        login_allowed=lambda session, user: True,
        account_created=lambda session, user, origin: None,
    )


def admitting_gate() -> Extension:
    """Admits every signup attempt, even while public signup is closed."""
    return Extension(
        name="admitting_gate", signup_gate=lambda session, attempt: SignupDecision.ALLOW
    )


def recording_gate() -> Extension:
    """Keeps every attempt it sees and leaves the decision to the community."""

    def gate(session: Session, attempt: SignupAttempt) -> SignupDecision:
        ATTEMPTS.append(attempt)
        return SignupDecision.DEFER

    return Extension(name="recording_gate", signup_gate=gate)


def failing_signup_check() -> Extension:
    """Cannot tell whether signup is open."""
    return Extension(name="failing_signup_check", signup_open=_raise)


def vague_signup_check() -> Extension:
    """Answers the open-signup question with something other than a bool."""
    return Extension(name="vague_signup_check", signup_open=lambda session: "yes")


def failing_signup_gate() -> Extension:
    """Has a signup gate that raises."""
    return Extension(name="failing_signup_gate", signup_gate=_raise)


def vague_signup_gate() -> Extension:
    """Answers with the word instead of a SignupDecision."""
    return Extension(name="vague_signup_gate", signup_gate=lambda session, attempt: "allow")


def colliding_account_fields() -> Extension:
    """Returns an account field the community already returns."""
    return Extension(
        name="colliding_account_fields", account_fields=lambda session, user: {"role": "operator"}
    )


def echo_account_fields() -> Extension:
    """Returns the account field the sample extension returns."""
    return Extension(
        name="echo_account_fields", account_fields=lambda session, user: {"sample_note_count": 0}
    )


def failing_account_fields() -> Extension:
    """Has account fields that raise."""
    return Extension(name="failing_account_fields", account_fields=_raise)


def uncallable_hook() -> Extension:
    """Sets a hook to a value that cannot be called."""
    return Extension(name="uncallable_hook", account_fields="not a function")  # type: ignore[arg-type]


def community_exemption() -> Extension:
    """Exempts a community operation from the legal gate."""
    return Extension(
        name="community_exemption", legal_gate_exempt=frozenset({("GET", "/projects")})
    )


def malformed_exemption() -> Extension:
    """Names an exemption without an upper-case method and a leading slash."""
    return Extension(
        name="malformed_exemption", legal_gate_exempt=frozenset({("get", "sample/notes")})
    )


def second_legal_documents() -> Extension:
    """Provides the legal documents a second time."""
    return Extension(name="second_legal_documents", legal_documents=CommunityLegalDocuments())


def not_legal_documents() -> Extension:
    """Provides an object that lacks the methods of LegalDocuments."""
    return Extension(name="not_legal_documents", legal_documents=object())  # type: ignore[arg-type]


class _FailingDocuments(CommunityLegalDocuments):
    def acceptance(self, user: User, kind: Any) -> tuple[str, str]:
        raise RuntimeError("the terms could not be read")


def failing_legal_documents() -> Extension:
    """Provides documents whose acceptance text cannot be read."""
    return Extension(name="failing_legal_documents", legal_documents=_FailingDocuments())


def failing_blocker() -> Extension:
    """Cannot tell whether a deletion has to wait."""
    return Extension(name="failing_blocker", erasure_blockers=_raise)


def vague_blocker() -> Extension:
    """Answers with words instead of ErasureBlocker values."""
    return Extension(name="vague_blocker", erasure_blockers=lambda session, user, org: ["busy"])


def failing_participant() -> Extension:
    """Cannot erase its rows."""
    return Extension(name="failing_participant", before_erasure=_raise)


def colliding_export() -> Extension:
    """Exports a table under a community name."""
    return Extension(
        name="colliding_export", export_tables=lambda session, user: {"projects": [{"id": 1}]}
    )


def echo_export() -> Extension:
    """Exports a table under the name the sample extension uses."""
    return Extension(
        name="echo_export", export_tables=lambda session, user: {"sample_notes": [{"id": 1}]}
    )


def unsafe_export_name() -> Extension:
    """Exports a table whose name would leave the archive's data folder."""
    return Extension(
        name="unsafe_export_name", export_tables=lambda session, user: {"../escape": [{"id": 1}]}
    )


def failing_export() -> Extension:
    """Cannot export its tables."""
    return Extension(name="failing_export", export_tables=_raise)


def broken_rows_export() -> Extension:
    """Exports rows that fail while they are read."""

    def rows() -> Iterator[dict[str, Any]]:
        yield {"id": 1}
        raise RuntimeError("the rows ran out")

    return Extension(
        name="broken_rows_export", export_tables=lambda session, user: {"broken_rows": rows()}
    )


def opaque_export() -> Extension:
    """Exports a value that has no JSON form."""
    return Extension(
        name="opaque_export", export_tables=lambda session, user: {"opaque_rows": [{"value": {1}}]}
    )


def secretive_export() -> Extension:
    """Exports rows with a secret column, a nested secret, a timestamp and an empty table."""

    def tables(session: Session, user: User) -> dict[str, list[dict[str, Any]]]:
        return {
            "keyed_rows": [
                {
                    "label": "kept",
                    "password_hint": "left out",
                    "api_token": "left out",
                    "access_key_id": "left out",
                    "authorization_header": "left out",
                    "passcode_hint": "left out",
                    "settings": {"api_key": "left out", "colour": "kept"},
                    "created_at": datetime(2026, 12, 6, 12, 0, tzinfo=UTC),
                }
            ],
            "empty_rows": [],
        }

    return Extension(name="secretive_export", export_tables=tables)


def community_subject() -> Extension:
    """Declares the community's workspace subject as its own."""
    return Extension(
        name="community_subject",
        erasure_subjects=(ErasureSubject("workspace", lambda session, event, settings: False),),
    )


def echo_subject() -> Extension:
    """Declares the subject the sample extension declares."""
    return Extension(
        name="echo_subject",
        erasure_subjects=(
            ErasureSubject("sample_contact", lambda session, event, settings: False),
        ),
    )


def malformed_vocabulary() -> Extension:
    """Names an erasure reason the journal cannot store."""
    return Extension(name="malformed_vocabulary", erasure_reasons=frozenset({"Not A Word"}))


async def _later(*_: object) -> None:
    return None


def _yielding(*_: object) -> Iterator[None]:
    yield None


class _AwaitedGate:
    async def __call__(self, session: Session, attempt: SignupAttempt) -> SignupDecision:
        return SignupDecision.DEFER


class _AwaitedDocuments(CommunityLegalDocuments):
    async def versions(self) -> LegalVersions:  # type: ignore[override]
        return CommunityLegalDocuments().versions()


class _VersionlessDocuments(CommunityLegalDocuments):
    def versions(self) -> LegalVersions:
        raise RuntimeError("the versions could not be read")


def async_participant() -> Extension:
    """Erases its rows in an async function, which a synchronous call never runs."""
    return Extension(name="async_participant", before_erasure=_later)


def generator_blockers() -> Extension:
    """Answers the erasure check from a generator function."""
    return Extension(name="generator_blockers", erasure_blockers=_yielding)


def async_callable_gate() -> Extension:
    """Decides signups with an object whose call is async."""
    return Extension(name="async_callable_gate", signup_gate=_AwaitedGate())


def async_replay() -> Extension:
    """Replays its journal subject in an async function."""
    return Extension(
        name="async_replay",
        erasure_subjects=(ErasureSubject("awaited_entry", _later),),
        erasure_reasons=frozenset({"awaited_request"}),
    )


def async_legal_documents() -> Extension:
    """Provides legal documents whose versions are async."""
    return Extension(name="async_legal_documents", legal_documents=_AwaitedDocuments())


def returning_participant() -> Extension:
    """Returns something from before_erasure instead of erasing in place."""
    return Extension(name="returning_participant", before_erasure=lambda session, scope, id: True)


def leaky_signup_gate() -> Extension:
    """Fails with the attempt's address in its message."""

    def gate(session: Session, attempt: SignupAttempt) -> SignupDecision:
        raise RuntimeError(f"cannot decide for {attempt.email}")

    return Extension(name="leaky_signup_gate", signup_gate=gate)


def broken_legal_versions() -> Extension:
    """Provides legal documents that cannot name their versions."""
    return Extension(name="broken_legal_versions", legal_documents=_VersionlessDocuments())


def _fragile(session: Session, event: ErasureEvent, settings: Settings) -> bool:
    raise RuntimeError("the restored entries could not be read")


def failing_replay() -> Extension:
    """Declares a subject whose replay raises."""
    return Extension(
        name="failing_replay",
        erasure_subjects=(ErasureSubject("fragile_entry", _fragile),),
        erasure_reasons=frozenset({"fragile_request"}),
    )


def vague_replay() -> Extension:
    """Declares a subject whose replay answers something other than True or False."""
    return Extension(
        name="vague_replay",
        erasure_subjects=(ErasureSubject("vague_entry", lambda session, event, settings: "done"),),
        erasure_reasons=frozenset({"vague_request"}),
    )
