"""Request bodies of the live companion routes and structured brainstorm results."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from sixsentences_server.interviews.companion.limits import (
    MAX_BATCH_SEGMENTS,
    MAX_PROJECT_BRAINSTORM_MANUAL_CHARS,
    MAX_PROJECT_BRAINSTORM_SESSIONS,
    MAX_QUESTION_CHARS,
    MAX_SEGMENT_CHARS,
    MAX_SESSION_MS,
)


class LiveConsent(BaseModel):
    participants_notified: bool
    notice_text: str = Field(min_length=3, max_length=1_000)


class LiveSessionCreate(BaseModel):
    client_session_id: str = Field(min_length=8, max_length=100, pattern=r"^[A-Za-z0-9_-]+$")
    title: str = Field(default="Live conversation", min_length=1, max_length=300)
    purpose: Literal["conversation", "brainstorm"] = "conversation"
    project_id: int | None = None
    language: Literal["auto", "de", "en"] = "auto"
    consent: LiveConsent | None = None


class BrainstormFilingChallenge(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_revision: int = Field(ge=0)
    source_project_id: int = Field(ge=1)
    source_document_id: str = Field(min_length=8, max_length=16)
    source_document_revision: int = Field(ge=0)


class BrainstormDeleteChallenge(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_revision: int = Field(ge=0)
    impact_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    affected_document_count: int = Field(ge=0)
    affected_synthesis_count: int = Field(ge=0)
    pending_synthesis_count: int = Field(ge=0)


class BrainstormSessionDeleteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    confirm_project_cleanup: Literal[True]
    cleanup_challenge: BrainstormDeleteChallenge


class LiveSessionPatch(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=300)
    project_id: int | None = None
    language: Literal["auto", "de", "en"] | None = None
    invalidate_project_document: bool = False
    expected_revision: int | None = Field(default=None, ge=0)
    invalidation_challenge: BrainstormFilingChallenge | None = None


class LiveSegment(BaseModel):
    client_event_id: str = Field(min_length=8, max_length=100, pattern=r"^[A-Za-z0-9_.:-]+$")
    channel: Literal["microphone", "system", "typed"]
    speaker: str = Field(default="Speaker", min_length=1, max_length=160)
    start_ms: int = Field(ge=0, le=MAX_SESSION_MS)
    end_ms: int = Field(gt=0, le=MAX_SESSION_MS)
    text: str = Field(min_length=1, max_length=MAX_SEGMENT_CHARS)
    is_final: Literal[True] = True


class LiveSegmentBatch(BaseModel):
    segments: list[LiveSegment] = Field(min_length=1, max_length=MAX_BATCH_SEGMENTS)


class LiveAskCreate(BaseModel):
    client_request_id: str = Field(
        min_length=8,
        max_length=100,
        pattern=r"^[A-Za-z0-9_.:-]+$",
    )
    question: str = Field(min_length=2, max_length=MAX_QUESTION_CHARS)
    context_through_sequence: int | None = Field(default=None, ge=1)


class LiveBrainstormCreate(BaseModel):
    client_request_id: str = Field(
        min_length=8,
        max_length=100,
        pattern=r"^[A-Za-z0-9_.:-]+$",
    )
    output_language: Literal["de", "en"]
    context_through_sequence: int = Field(ge=1)
    schema_version: Literal[1] = 1


class ProjectBrainstormSynthesisCreate(BaseModel):
    client_request_id: str = Field(
        min_length=8,
        max_length=100,
        pattern=r"^[A-Za-z0-9_.:-]+$",
    )
    output_language: Literal["de", "en"]
    session_ids: list[str] = Field(default_factory=list, max_length=MAX_PROJECT_BRAINSTORM_SESSIONS)
    include_all_completed: bool = False
    expected_document_revision: int = Field(ge=0)
    schema_version: Literal[1] = 1


class ProjectBrainstormSynthesisRetry(BaseModel):
    client_request_id: str = Field(
        min_length=8,
        max_length=100,
        pattern=r"^[A-Za-z0-9_.:-]+$",
    )
    expected_document_revision: int = Field(ge=0)


class ProjectBrainstormDocumentPatch(BaseModel):
    manual_markdown: str = Field(max_length=MAX_PROJECT_BRAINSTORM_MANUAL_CHARS)
    expected_revision: int = Field(ge=0)


_ShortText = Annotated[str, Field(min_length=1, max_length=300)]
_Description = Annotated[str, Field(min_length=1, max_length=600)]


class BrainstormTheme(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    title: _ShortText
    description: _Description


class BrainstormIdea(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    title: _ShortText
    description: _Description


class BrainstormNextStep(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    action: _Description
    owner: Annotated[str, Field(min_length=1, max_length=160)] | None = None


class BrainstormEvidence(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    kind: Literal[
        "summary",
        "themes",
        "ideas",
        "open_questions",
        "decisions",
        "next_steps",
    ]
    index: int = Field(ge=0, le=20)
    segment_id: str = Field(min_length=8, max_length=100)
    quote: str = Field(min_length=1, max_length=500)


class BrainstormResult(BaseModel):
    """Stable language-neutral response shape for Companion clients."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    summary: str = Field(min_length=1, max_length=2_000)
    themes: list[BrainstormTheme] = Field(default_factory=list, max_length=8)
    ideas: list[BrainstormIdea] = Field(default_factory=list, max_length=12)
    open_questions: list[_ShortText] = Field(default_factory=list, max_length=10)
    decisions: list[_ShortText] = Field(default_factory=list, max_length=10)
    next_steps: list[BrainstormNextStep] = Field(default_factory=list, max_length=12)
    evidence: list[BrainstormEvidence] = Field(min_length=1, max_length=80)


class ProjectBrainstormEvidence(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    session_id: str = Field(min_length=8, max_length=16)
    segment_id: str = Field(min_length=8, max_length=100)
    quote: str = Field(min_length=1, max_length=500)


class ProjectBrainstormCluster(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    id: str = Field(min_length=2, max_length=40, pattern=r"^[A-Za-z0-9_-]+$")
    title: _ShortText
    summary: str = Field(min_length=1, max_length=1_200)
    session_ids: list[str] = Field(min_length=1, max_length=MAX_PROJECT_BRAINSTORM_SESSIONS)
    evidence: list[ProjectBrainstormEvidence] = Field(min_length=1, max_length=20)


class ProjectBrainstormConnection(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    title: _ShortText
    description: str = Field(min_length=1, max_length=1_200)
    cluster_ids: list[str] = Field(min_length=2, max_length=12)
    evidence: list[ProjectBrainstormEvidence] = Field(min_length=2, max_length=20)


class ProjectBrainstormResult(BaseModel):
    """A grounded document that may deliberately retain disconnected clusters."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    title: _ShortText
    summary: str = Field(min_length=1, max_length=2_000)
    summary_evidence: list[ProjectBrainstormEvidence] = Field(min_length=1, max_length=20)
    clusters: list[ProjectBrainstormCluster] = Field(min_length=1, max_length=40)
    connections: list[ProjectBrainstormConnection] = Field(default_factory=list, max_length=40)
    unconnected_cluster_ids: list[str] = Field(default_factory=list, max_length=40)
    source_session_ids: list[str] = Field(
        min_length=2,
        max_length=MAX_PROJECT_BRAINSTORM_SESSIONS,
    )


class CompanionPairCreate(BaseModel):
    code_challenge: str = Field(min_length=43, max_length=43, pattern=r"^[A-Za-z0-9_-]+$")
    state: str = Field(min_length=16, max_length=128, pattern=r"^[A-Za-z0-9_.~-]+$")
    device_name: str | None = Field(default=None, max_length=120)


class CompanionPairExchange(BaseModel):
    code: str = Field(min_length=20, max_length=200)
    code_verifier: str = Field(min_length=43, max_length=128, pattern=r"^[A-Za-z0-9._~-]+$")
