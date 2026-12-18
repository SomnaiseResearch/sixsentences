"""The setup of a Writer turn: its prompts and the contracts its request sets."""

import re
from typing import Any

from sixsentences_server.agent.actions import workspace_action_types_requested
from sixsentences_server.core.assistant_preferences import (
    assistant_preference_context,
    assistant_system_instruction,
)
from sixsentences_server.core.conversation import render_model_aware_context
from sixsentences_server.core.locale import response_language_instruction
from sixsentences_server.writer.assistant.context import (
    _visual_evidence_context,
    build_context,
    writer_selection_prompt,
)
from sixsentences_server.writer.assistant.edits import _edit_anchor_catalog, _known_asset_references
from sixsentences_server.writer.assistant.intents import (
    _STRICT_PLACEHOLDER_CLEANUP_REQUEST,
    _TEMPLATE_CLEANUP_REQUEST,
    _requests_manuscript_mutation,
    _requests_template_cleanup,
)
from sixsentences_server.writer.assistant.limits import _LOCAL_EDIT_MAX_TOKENS
from sixsentences_server.writer.assistant.prompts import _DIRECT_RESPONSE_SYSTEM, _SYSTEM
from sixsentences_server.writer.assistant.stages.state import WriterContext, WriterRequest
from sixsentences_server.writer.assistant.structure import (
    _manuscript_structure_report,
    _writer_target_names,
)
from sixsentences_server.writer.dataset_context import requests_dataset_evidence


def gather_context(request: WriterRequest) -> WriterContext:
    """Build the prompts of the turn and derive the contracts its request sets."""

    required_dataset_handles = (
        {f"dataset:{index}" for index, _ in enumerate(request.datasets or [], start=1)}
        if request.include_research_context
        and request.dataset_scope_allowed
        and requests_dataset_evidence(request.message, request.dataset_profiles, request.history)
        else set()
    )
    initial_structure_report, strict_placeholder_cleanup, template_cleanup_contract = (
        _template_cleanup(request)
    )
    workspace_context, iterative_workspace_context = _workspace_contexts(request)
    parts = _prompt_parts(
        request, workspace_context, initial_structure_report, template_cleanup_contract
    )
    iterative_context = "\n\n".join([iterative_workspace_context, *parts[1:]])
    parts.append(f"USER: {request.message}")
    agent_prompt = "\n\n".join(parts)
    system_prompt = (
        _SYSTEM
        + response_language_instruction(request.response_language)
        + assistant_system_instruction(request.assistant_preferences)
    )
    direct_system_prompt = system_prompt + _DIRECT_RESPONSE_SYSTEM
    max_tokens = (
        _LOCAL_EDIT_MAX_TOKENS
        if request.local_edit
        else 4_800
        if _requests_manuscript_mutation(request.message)
        else 3_200
    )
    known_citations = {
        str(citation.get("key") or "").strip()
        for citation in request.citations
        if str(citation.get("key") or "").strip()
    }
    known_assets = _known_asset_references(request.assets)
    visual_evidence_context = _visual_evidence_context(
        request.project_files,
        request.works,
        request.datasets,
        request.interview_evidence,
        request.survey_evidence,
    )
    existing_visual_reuse_requested, visual_outcome_requested = _visual_outcome(
        request, known_assets
    )
    requested_edit_targets, explicit_edit_target_count, require_named_target_coverage = (
        _edit_targets(request)
    )
    return WriterContext(
        agent_prompt=agent_prompt,
        iterative_context=iterative_context,
        system_prompt=system_prompt,
        direct_system_prompt=direct_system_prompt,
        required_dataset_handles=required_dataset_handles,
        initial_structure_report=initial_structure_report,
        strict_placeholder_cleanup=strict_placeholder_cleanup,
        template_cleanup_contract=template_cleanup_contract,
        max_tokens=max_tokens,
        known_citations=known_citations,
        known_assets=known_assets,
        visual_evidence_context=visual_evidence_context,
        existing_visual_reuse_requested=existing_visual_reuse_requested,
        visual_outcome_requested=visual_outcome_requested,
        requested_edit_targets=requested_edit_targets,
        explicit_edit_target_count=explicit_edit_target_count,
        require_named_target_coverage=require_named_target_coverage,
    )


def _template_cleanup(request: WriterRequest) -> tuple[dict[str, Any], bool, bool]:
    """Report the template residue and decide whether the turn must clean it up."""

    initial_structure_report = _manuscript_structure_report(request.project_files)
    explicit_template_cleanup = bool(_TEMPLATE_CLEANUP_REQUEST.search(request.message))
    strict_placeholder_cleanup = bool(_STRICT_PLACEHOLDER_CLEANUP_REQUEST.search(request.message))
    template_cleanup_contract = (
        not request.local_edit
        and _requests_template_cleanup(request.message)
        and (explicit_template_cleanup or bool(initial_structure_report.get("template_like")))
    )
    return initial_structure_report, strict_placeholder_cleanup, template_cleanup_contract


def _workspace_contexts(request: WriterRequest) -> tuple[str, str]:
    """The workspace context of a direct reply and the catalog the agent starts from."""

    workspace_context = build_context(
        request.project_files,
        request.active_path,
        request.citations,
        request.assets,
        request.works,
        request.compile_errors,
        request.compile_log,
        request.attachments,
        request.datasets,
        request.interview_evidence,
        request.survey_evidence,
        include_research_context=request.include_research_context,
        selection=request.selection,
    )
    iterative_workspace_context = workspace_context
    if not request.local_edit:
        iterative_workspace_context = build_context(
            request.project_files,
            request.active_path,
            request.citations,
            request.assets,
            request.works,
            request.compile_errors,
            request.compile_log,
            request.attachments,
            request.datasets,
            request.interview_evidence,
            request.survey_evidence,
            include_research_context=request.include_research_context,
            selection=request.selection,
            project_manifest_only=True,
        )
    return workspace_context, iterative_workspace_context


def _prompt_parts(
    request: WriterRequest,
    workspace_context: str,
    initial_structure_report: dict[str, Any],
    template_cleanup_contract: bool,
) -> list[str]:
    """The parts of the prompt before the request: context, history, scope and contracts."""

    convo = render_model_aware_context(
        request.history,
        pool=request.pool,
        local_edit=request.local_edit,
        current_request=request.message,
    )
    parts = [workspace_context]
    if convo:
        parts.append(convo)
    if request.evidence_scope_note and request.include_research_context:
        parts.append(request.evidence_scope_note)
    if not request.dataset_scope_allowed:
        parts.append(
            "DATASET EVIDENCE IS EXCLUDED FOR THIS TURN. Do not read linked datasets "
            "or reuse their values from older conversation turns. Answer only from "
            "the currently permitted source context."
        )
    selection_prompt = writer_selection_prompt(request.selection, request.active_path)
    if selection_prompt:
        parts.append(selection_prompt)
    preference_context = assistant_preference_context(request.assistant_preferences)
    if preference_context:
        parts.append(preference_context)
    if not request.local_edit and _requests_manuscript_mutation(request.message):
        # Give the first model call a few exact raw-source anchors alongside
        # the manifest. These bounded anchors preserve exact-match safety for
        # simple changes while read_file/search_project remain available for
        # broader or cross-file work.
        parts.append(
            "SAFE EDIT ANCHORS (raw source without line numbers; copy one "
            "complete path/find pair exactly when proposing an edit):\n"
            + _edit_anchor_catalog(request.project_files, request.active_path, limit=6)
        )
    if template_cleanup_contract:
        parts.append(
            "TEMPLATE CLEANUP CONTRACT: The current project contains "
            f"{initial_structure_report['marker_count']} recognizable boilerplate "
            "markers. Call inspect_document_structure before drafting edits. The final "
            "cumulative candidate must contain none of the reported placeholder, dummy, "
            "instructional or empty-section residue. Preserve required LaTeX formatting, "
            "but do not append the requested report alongside unchanged sample content."
        )
    return parts


def _visual_outcome(request: WriterRequest, known_assets: set[str]) -> tuple[bool, bool]:
    """Whether the request reuses an existing visual and whether it requires a new one."""

    message_folded = request.message.casefold()
    references_known_asset = any(
        reference.casefold() in message_folded for reference in known_assets
    )
    references_existing_visual = bool(
        request.assets
        and re.search(
            r"\b(?:existing|uploaded|attached|vorhanden\w*|hochgeladen\w*|"
            r"angeh(?:ä|ae)ngt\w*)\b.{0,60}\b(?:figure|image|graphic|visual|"
            r"abbildung|bild|grafik)\w*\b",
            request.message,
            re.IGNORECASE,
        )
    )
    explicitly_requests_new_visual = bool(
        re.search(
            r"\b(?:create|generate|render|draw|design|erstell\w*|generier\w*|"
            r"zeichne\w*|rendere\w*)\b.{0,80}\b(?:(?:new|additional|separate|"
            r"neu\w*|zus(?:ä|ae)tzlich\w*)\s+)?(?:visual|figure|image|graphic|"
            r"diagram|plot|visualisierung|abbildung|bild|grafik|diagramm)\w*\b",
            request.message,
            re.IGNORECASE,
        )
    )
    existing_visual_reuse_requested = (
        references_known_asset or references_existing_visual
    ) and not explicitly_requests_new_visual
    visual_outcome_requested = (
        "create_visual" in workspace_action_types_requested(request.message)
        and not existing_visual_reuse_requested
    )
    return existing_visual_reuse_requested, visual_outcome_requested


def _edit_targets(request: WriterRequest) -> tuple[set[str], int, bool]:
    """The manuscript targets the request names and whether each must be covered."""

    requested_edit_targets = _writer_target_names(request.message)
    explicit_edit_target_count = len(requested_edit_targets)
    explicit_multi_target_marker = bool(
        re.search(r"\b(?:both|beide\w*)\b", request.message, re.IGNORECASE)
    )
    explicit_multi_target_contract = (
        explicit_multi_target_marker and explicit_edit_target_count >= 2
    )
    require_named_target_coverage = (
        explicit_multi_target_contract and _requests_manuscript_mutation(request.message)
    )
    return requested_edit_targets, explicit_edit_target_count, require_named_target_coverage
