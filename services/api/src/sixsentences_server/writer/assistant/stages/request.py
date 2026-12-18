"""The first stage of a Writer turn: classify the request and settle its evidence scope."""

from collections.abc import Callable
from typing import Any

from sixsentences_server.agent.events import emit_agent_event
from sixsentences_server.core.models import WorkRecord
from sixsentences_server.llm.pool import LLMPool
from sixsentences_server.writer.assistant.intents import (
    _project_only_rewrite_request,
    _requests_manuscript_mutation,
    _wording_only_rewrite_request,
    is_local_writer_edit_request,
)
from sixsentences_server.writer.assistant.protocol import AssistantTurn
from sixsentences_server.writer.assistant.stages.state import WriterRequest
from sixsentences_server.writer.context_scope import resolve_writer_evidence_scope
from sixsentences_server.writer.dataset_context import exact_dataset_profile_answer


def classify_request(
    pool: LLMPool,
    *,
    project_files: dict[str, str],
    active_path: str,
    message: str,
    citations: list[dict[str, Any]],
    assets: list[str],
    works: list[WorkRecord],
    history: list[dict[str, str]],
    selection: dict[str, Any] | None,
    compile_errors: list[dict[str, Any]] | None,
    compile_log: str | None,
    attachments: list[dict[str, Any]] | None,
    datasets: list[str] | None,
    dataset_profiles: list[dict[str, Any]] | None,
    interview_evidence: list[dict[str, Any]] | None,
    survey_evidence: list[dict[str, Any]] | None,
    evidence_scope_note: str,
    response_language: str,
    assistant_preferences: dict[str, Any] | None,
    candidate_compiler: Callable[[list[dict[str, Any]]], dict[str, Any]] | None,
) -> WriterRequest:
    """Classify what the request asks for and narrow the datasets to the turn's scope.

    Emits the event that the manuscript workspace was read.
    """

    local_edit = is_local_writer_edit_request(
        message,
        selection,
        has_compile_errors=bool(compile_errors),
    )
    project_only_rewrite = _project_only_rewrite_request(message)
    rewrite_request = message if _wording_only_rewrite_request(message) else None
    include_research_context = not (local_edit or project_only_rewrite)
    dataset_scope_allowed = resolve_writer_evidence_scope(message, history).include_datasets
    if not include_research_context or not dataset_scope_allowed:
        datasets, dataset_profiles = None, None
    emit_agent_event(
        "context.loaded",
        tool="manuscript.inspect",
        label="Read the manuscript workspace",
        detail=(
            f"{len(project_files)} project files, {len(citations)} citations, "
            f"{len(assets)} figures and workspace context"
        ),
    )
    return WriterRequest(
        pool=pool,
        project_files=project_files,
        active_path=active_path,
        message=message,
        citations=citations,
        assets=assets,
        works=works,
        history=history,
        selection=selection,
        compile_errors=compile_errors,
        compile_log=compile_log,
        attachments=attachments,
        datasets=datasets,
        dataset_profiles=dataset_profiles,
        interview_evidence=interview_evidence,
        survey_evidence=survey_evidence,
        evidence_scope_note=evidence_scope_note,
        response_language=response_language,
        assistant_preferences=assistant_preferences,
        candidate_compiler=candidate_compiler,
        local_edit=local_edit,
        project_only_rewrite=project_only_rewrite,
        rewrite_request=rewrite_request,
        include_research_context=include_research_context,
        dataset_scope_allowed=dataset_scope_allowed,
    )


def answer_from_dataset_profile(request: WriterRequest) -> AssistantTurn | None:
    """Answer a plain profile question from the saved dataset statistics, else None."""

    # Straightforward profile questions use server-owned statistics. A model
    # must not invent arithmetic (or row identities) for values we already hold.
    exact_profile_reply = (
        exact_dataset_profile_answer(
            request.message,
            request.dataset_profiles,
            language=request.response_language,
            history=request.history,
        )
        if request.include_research_context
        and request.dataset_scope_allowed
        and not _requests_manuscript_mutation(request.message)
        else None
    )
    if exact_profile_reply is not None:
        emit_agent_event(
            "tool.started",
            tool="manuscript.read_dataset_profile",
            label="Read linked dataset statistics",
            detail="Reading the current linked dataset's saved full-table profile.",
        )
        emit_agent_event(
            "tool.completed",
            tool="manuscript.read_dataset_profile",
            label="Linked dataset statistics checked",
            detail="The requested statistics came directly from the current dataset profile.",
        )
        return AssistantTurn(reply=exact_profile_reply, tools_used=("read_dataset_profile",))
    return None
