"""State shared by the stages of one Writer turn."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from sixsentences_server.core.models import WorkRecord
from sixsentences_server.llm.pool import LLMPool


@dataclass(frozen=True)
class WriterRequest:
    """The arguments of one run_assistant_turn call and what the request asks for.

    The datasets and their profiles are already narrowed to the evidence the turn may
    use.
    """

    pool: LLMPool
    project_files: dict[str, str]
    active_path: str
    message: str
    citations: list[dict[str, Any]]
    assets: list[str]
    works: list[WorkRecord]
    history: list[dict[str, str]]
    selection: dict[str, Any] | None
    compile_errors: list[dict[str, Any]] | None
    compile_log: str | None
    attachments: list[dict[str, Any]] | None
    datasets: list[str] | None
    dataset_profiles: list[dict[str, Any]] | None
    interview_evidence: list[dict[str, Any]] | None
    survey_evidence: list[dict[str, Any]] | None
    evidence_scope_note: str
    response_language: str
    assistant_preferences: dict[str, Any] | None
    candidate_compiler: Callable[[list[dict[str, Any]]], dict[str, Any]] | None
    local_edit: bool
    project_only_rewrite: bool
    rewrite_request: str | None
    include_research_context: bool
    dataset_scope_allowed: bool


@dataclass(frozen=True)
class WriterContext:
    """The prompts and request contracts the setup of a turn derived, read by later stages.

    None of these values is rebound after the setup, and no stage changes the sets or the
    structure report in place.
    """

    agent_prompt: str
    iterative_context: str
    system_prompt: str
    direct_system_prompt: str
    required_dataset_handles: set[str]
    initial_structure_report: dict[str, Any]
    strict_placeholder_cleanup: bool
    template_cleanup_contract: bool
    max_tokens: int
    known_citations: set[str]
    known_assets: set[str]
    visual_evidence_context: str
    existing_visual_reuse_requested: bool
    visual_outcome_requested: bool
    requested_edit_targets: set[str]
    explicit_edit_target_count: int
    require_named_target_coverage: bool
