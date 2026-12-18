"""The Writer's project-aware editing assistant.

A document-bound chat whose replies may carry EDIT PROPOSALS: exact
file-scoped find/replace pairs against the LaTeX project. Nothing is ever applied
silently — the client renders each proposal as a diff the author accepts or
discards. Iterative turns begin with project and evidence catalogs, then inspect
exact source or evidence on demand through bounded read-only tools. A selected
local rewrite keeps a small line-numbered excerpt instead. Highlighted compiled
PDF passages must still be traced back to source before editing.
"""

import json
from collections.abc import Callable
from typing import Any

from sixsentences_server.agent.actions import (
    ground_visual_proposal,
    normalize_workspace_actions_for_request,
    scope_workspace_actions_to_current_resource,
    workspace_action_types_requested,
)
from sixsentences_server.agent.events import (
    emit_agent_event,
    emit_change_events,
    safe_agent_text,
    safe_event_value,
)
from sixsentences_server.agent.loop import (
    AgentFinalValidation,
    AgentLimits,
    AgentRunner,
    AgentTool,
    AgentToolResult,
)
from sixsentences_server.agent.runtime import review_action_coverage
from sixsentences_server.core.grounding import structured_response_failure
from sixsentences_server.core.models import WorkRecord
from sixsentences_server.core.structured_output import (
    extract_complete_string_field,
    recover_action_free_answer,
    recover_structured_object,
    request_structured_completion,
)
from sixsentences_server.figures.limits import FIGURE_PROMPT_MAX_CHARACTERS
from sixsentences_server.llm.base import LLMCancelledError
from sixsentences_server.llm.pool import LLMPool
from sixsentences_server.llm.providers import ProviderError
from sixsentences_server.writer.assistant.edits import (
    _citation_keys,
    _deterministic_section_deletion,
    _edit_anchor_catalog,
    _project_after_writer_edits,
    _validated_writer_edits,
)
from sixsentences_server.writer.assistant.evidence_tools import _writer_evidence_tools
from sixsentences_server.writer.assistant.intents import (
    _requests_manuscript_mutation,
)
from sixsentences_server.writer.assistant.interviews import (
    _INTERVIEW_QUOTE_REQUEST,
    _INTERVIEW_SPEAKER_REQUEST,
    _INTERVIEW_TIMESTAMP_REQUEST,
    _contains_source_text,
    _has_requested_interview_attribution,
    _repair_requested_interview_attribution,
    _transcript_timestamp,
)
from sixsentences_server.writer.assistant.limits import (
    _MAX_FILE,
    _MAX_PROJECT,
    MAX_WRITER_EDITS,
)
from sixsentences_server.writer.assistant.project_tools import _EVIDENCE_HANDLE, _writer_agent_tools
from sixsentences_server.writer.assistant.protocol import (
    _WRITER_RESPONSE_KEYS,
    AssistantTurn,
    _writer_json_object,
    _WriterAgentPool,
    _WriterAgentProtocolFallback,
)
from sixsentences_server.writer.assistant.repair import (
    _WRITER_COMPILE_REPAIR_TOOLS,
    _WRITER_EDIT_REPAIR_TOOLS,
    _WriterRepairState,
)
from sixsentences_server.writer.assistant.replies import (
    _clarify_pending_writer_review,
    _project_only_reply,
    _writer_public_update,
)
from sixsentences_server.writer.assistant.stages.context import gather_context
from sixsentences_server.writer.assistant.stages.request import (
    answer_from_dataset_profile,
    classify_request,
)
from sixsentences_server.writer.assistant.structure import (
    _manuscript_structure_report,
    _remaining_cleanup_markers,
    _writer_edit_target_coverage,
    _writer_identity_receipts,
)


def run_assistant_turn(
    pool: LLMPool,
    *,
    project_files: dict[str, str],
    active_path: str,
    message: str,
    citations: list[dict[str, Any]],
    assets: list[str],
    works: list[WorkRecord],
    history: list[dict[str, str]],
    selection: dict[str, Any] | None = None,
    compile_errors: list[dict[str, Any]] | None = None,
    compile_log: str | None = None,
    attachments: list[dict[str, Any]] | None = None,
    datasets: list[str] | None = None,
    dataset_profiles: list[dict[str, Any]] | None = None,
    interview_evidence: list[dict[str, Any]] | None = None,
    survey_evidence: list[dict[str, Any]] | None = None,
    evidence_scope_note: str = "",
    response_language: str = "en",
    assistant_preferences: dict[str, Any] | None = None,
    candidate_compiler: Callable[[list[dict[str, Any]]], dict[str, Any]] | None = None,
) -> AssistantTurn:
    request = classify_request(
        pool,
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
    )
    profile_turn = answer_from_dataset_profile(request)
    if profile_turn is not None:
        return profile_turn
    context = gather_context(request)
    source_read_receipts: set[str] = set()
    structure_receipts: set[str] = set()

    def try_completion(
        target_pool: LLMPool,
        *,
        system: str,
        prompt: str,
        max_tokens: int,
    ) -> Any | None:
        """Return a completion or let the caller retain the last safe result."""

        try:
            return request_structured_completion(
                target_pool,
                system=system,
                prompt=prompt,
                max_tokens=max_tokens,
            )
        except ProviderError:
            return None

    compiled_edits: dict[str, dict[str, Any]] = {}
    iterative_tools_used: list[str] = []
    staged_edits: list[dict[str, str]] = []
    staged_step_ids: list[str] = []
    pending_step_id = ""
    repair_state = _WriterRepairState()
    sequential_final_accepted = False
    no_change_receipts: list[dict[str, Any]] = []
    no_change_terminal: bool | None = None
    empty_finish_attempts = 0
    sequential_edit_contract = (
        not request.local_edit
        and request.candidate_compiler is not None
        and _requests_manuscript_mutation(request.message)
    )
    minimum_repair_edit_count = 0

    def edit_signature(edits: list[dict[str, Any]]) -> str:
        return json.dumps(
            [
                {
                    "path": str(edit.get("path") or "main.tex"),
                    "find": str(edit.get("find") or ""),
                    "replace": str(edit.get("replace") or ""),
                }
                for edit in edits
            ],
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )

    def compiled_candidate_passed(edits: list[dict[str, Any]]) -> bool:
        """Return whether this exact ordered candidate has a successful receipt."""

        verification = compiled_edits.get(edit_signature(edits))
        return bool(verification and str(verification.get("status") or "").casefold() == "passed")

    def compile_exact_candidate(
        edits: list[dict[str, Any]],
    ) -> dict[str, Any] | None:
        """Compile one exact edit set once and expose a bounded public event."""

        if request.candidate_compiler is None:
            return None
        signature = edit_signature(edits)
        cached = compiled_edits.get(signature)
        if cached is not None:
            return cached
        emit_agent_event(
            "tool.started",
            tool="manuscript.compile_candidate",
            label="Compile the proposed manuscript changes",
            detail="Checking the exact proposed changes in a compile-ready manuscript.",
            input=safe_event_value(
                {
                    "files": sorted(
                        {str(edit.get("path") or request.active_path) for edit in edits}
                    ),
                    "edit_count": len(edits),
                }
            ),
        )
        try:
            verification = dict(request.candidate_compiler(edits))
        except LLMCancelledError:
            raise
        except Exception:  # noqa: BLE001 - deterministic compile failures fail closed
            verification = {
                "status": "failed",
                "errors": ["Candidate compilation was unavailable."],
                "log_tail": "",
            }
        compiled_edits[signature] = verification
        passed = str(verification.get("status") or "").casefold() == "passed"
        errors = verification.get("errors")
        emit_agent_event(
            "tool.completed" if passed else "tool.failed",
            tool="manuscript.compile_candidate",
            label=(
                "Candidate manuscript compiled"
                if passed
                else "Candidate manuscript needs a LaTeX correction"
            ),
            detail=(
                "The proposed edits compile successfully."
                if passed
                else "The candidate needs a LaTeX correction before review."
            ),
            output=safe_event_value(verification),
            result_count=len(errors) if isinstance(errors, list) else 0,
        )
        return verification

    def complete_applicable_edit_set(
        payload: dict[str, Any],
        validated: list[dict[str, Any]],
    ) -> bool:
        """Return whether every proposed edit survived deterministic validation."""

        raw_edits = payload.get("edits")
        if not isinstance(raw_edits, list) or not raw_edits or len(raw_edits) > MAX_WRITER_EDITS:
            return False
        return (
            all(isinstance(item, dict) for item in raw_edits)
            and len(validated) == len(raw_edits)
            and all(edit.get("applicable") is True for edit in validated)
        )

    def complete_edit_set_contract(
        payload: dict[str, Any],
        validated: list[dict[str, Any]],
    ) -> bool:
        """Return whether raw and validated edits describe the same complete set."""

        raw_edits = payload.get("edits")
        if (
            not isinstance(raw_edits, list)
            or len(raw_edits) > MAX_WRITER_EDITS
            or len(raw_edits) < minimum_repair_edit_count
        ):
            return False
        if not raw_edits:
            return not validated
        return complete_applicable_edit_set(payload, validated)

    def payload_with_validated_edits(
        payload: dict[str, Any],
        validated: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Bind server-generated repairs back to the raw whole-set contract."""

        rebound = dict(payload)
        rebound["edits"] = [
            {
                "path": str(edit.get("path") or request.active_path),
                "find": str(edit.get("find") or ""),
                "replace": str(edit.get("replace") or ""),
            }
            for edit in validated
        ]
        return rebound

    def canonical_edits(edits: list[dict[str, Any]]) -> list[dict[str, str]]:
        """Return the exact public edit fields used by the atomic review payload."""

        return [
            {
                "path": str(edit.get("path") or request.active_path),
                "find": str(edit.get("find") or ""),
                "replace": str(edit.get("replace") or ""),
            }
            for edit in edits
        ]

    def identity_outcome(payload: dict[str, Any]) -> list[dict[str, Any]]:
        """Recognize only a pure no-op, never discard staged or failed changes."""

        if (
            staged_edits
            or pending_step_id
            or repair_state.active
            or context.template_cleanup_contract
            or context.visual_outcome_requested
            or workspace_action_types_requested(request.message)
            or payload.get("visual_request") is not None
            or payload.get("workspace_actions") != []
        ):
            return []
        return _writer_identity_receipts(
            payload.get("edits"),
            project_files=request.project_files,
            active_path=request.active_path,
            message=request.message,
            selection=request.selection,
        )

    def unchanged_payload(verified: bool) -> dict[str, Any]:
        """Use server-authored copy without a mutation or approval claim."""

        german = request.response_language.lower().startswith("de")
        if verified:
            reply = (
                "Die vorgeschlagene Fassung entspricht bereits der vorhandenen Passage. "
                "Es wurde nichts geändert; eine Bestätigung ist nicht erforderlich."
                if german
                else "The proposed wording is identical to the existing passage. "
                "Nothing was changed; no approval is needed."
            )
        else:
            reply = (
                "Es liegt kein geprüfter Änderungsvorschlag vor. Dein Manuskript ist "
                "unverändert. Markiere die gewünschte Passage, wenn du sie anders "
                "formulieren möchtest."
                if german
                else "No verified edit proposal is available. Your manuscript is unchanged. "
                "Select the intended passage if you want different wording."
            )
        return {
            "reply": reply,
            "edits": [],
            "visual_request": None,
            "workspace_actions": [],
        }

    def finish_without_changes(verified: bool) -> AssistantTurn:
        """Exit before edit repair/coverage can manufacture a needless change."""

        payload = unchanged_payload(verified)
        emit_agent_event(
            "tool.completed" if verified else "tool.failed",
            tool="manuscript.propose_edits",
            label="Manuscript unchanged" if verified else "No manuscript change prepared",
            detail=payload["reply"],
            output={
                "status": "unchanged" if verified else "unverified",
                "matched_source_anchors": len(no_change_receipts) if verified else 0,
                "edit_count": 0,
                "compile_status": "not_requested",
            },
            result_count=0,
        )
        return AssistantTurn(reply=payload["reply"], tools_used=tuple(iterative_tools_used))

    def rollback_staged_interview_attribution() -> None:
        """Roll back from the earliest staged edit that corrupted attribution."""

        nonlocal pending_step_id, staged_edits
        if not staged_edits or not staged_step_ids:
            return
        require_quote = bool(_INTERVIEW_QUOTE_REQUEST.search(request.message))
        require_speaker = bool(_INTERVIEW_SPEAKER_REQUEST.search(request.message))
        require_timestamp = bool(_INTERVIEW_TIMESTAMP_REQUEST.search(request.message))
        culprit_index: int | None = None
        for index, edit in enumerate(staged_edits):
            find = str(edit.get("find") or "")
            replacement = str(edit.get("replace") or "")
            replacement_folded = replacement.casefold()
            for context in request.interview_evidence or []:
                for passage in context.get("passages") or []:
                    if not isinstance(passage, dict):
                        continue
                    quote = str(passage.get("text") or "").strip()
                    if not quote or not _contains_source_text(find, quote):
                        continue
                    speaker = str(passage.get("speaker") or "").strip().casefold()
                    timestamp = _transcript_timestamp(int(passage.get("start_ms") or 0))
                    quote_ok = not require_quote or _contains_source_text(
                        replacement,
                        quote,
                    )
                    speaker_ok = not require_speaker or bool(
                        speaker and speaker in replacement_folded
                    )
                    timestamp_ok = not require_timestamp or timestamp in replacement
                    if not (quote_ok and speaker_ok and timestamp_ok):
                        culprit_index = index
                        break
                if culprit_index is not None:
                    break
            if culprit_index is not None:
                break
        rollback_index = culprit_index if culprit_index is not None else 0
        pending_step_id = staged_step_ids[rollback_index]
        staged_edits = staged_edits[:rollback_index]
        del staged_step_ids[rollback_index:]

    def normalize_visual_candidate(
        candidate: Any,
    ) -> tuple[dict[str, Any] | None, str]:
        """Validate and ground a renderer request before it can complete the turn."""

        if candidate is None:
            return None, ""
        if not isinstance(candidate, dict):
            return None, "The visual request must be one complete structured object."
        if context.existing_visual_reuse_requested:
            return None, (
                "The request references an existing uploaded visual. Insert that asset "
                "with an exact manuscript edit rather than creating another visual."
            )
        visual_prompt = str(candidate.get("prompt") or "").strip()
        kind = str(candidate.get("kind") or "method")
        aspect_ratio = str(candidate.get("aspect_ratio") or "4:3")
        resolution = str(candidate.get("resolution") or "2k")
        try:
            review_passes = int(candidate.get("review_passes", 1))
        except (TypeError, ValueError):
            review_passes = 1
        if (
            len(visual_prompt) < 12
            or kind not in {"method", "architecture", "flow", "concept", "plot"}
            or aspect_ratio not in {"1:1", "4:3", "3:2", "16:9", "2:3"}
            or resolution not in {"1k", "2k", "4k"}
        ):
            return None, "The visual request did not satisfy the renderer contract."
        grounded = ground_visual_proposal(
            {
                "type": "create_visual",
                "prompt": visual_prompt[:FIGURE_PROMPT_MAX_CHARACTERS],
                "kind": kind,
                "aspect_ratio": aspect_ratio,
                "resolution": resolution,
                "review_passes": min(2, max(0, review_passes)),
            },
            request=request.message,
            context=context.visual_evidence_context,
        )
        if grounded.get("grounding_mode") == "missing_quantitative_data":
            note = str(grounded.get("grounding_note") or "").strip()
            return None, note or (
                "A quantitative plot needs exact labelled values from the source material."
            )
        return (
            {
                "prompt": str(grounded.get("prompt") or "")[:FIGURE_PROMPT_MAX_CHARACTERS],
                "kind": str(grounded.get("kind") or kind),
                "aspect_ratio": aspect_ratio,
                "resolution": resolution,
                "review_passes": min(2, max(0, review_passes)),
            },
            "",
        )

    def normalize_writer_workspace_candidates(
        raw_actions: Any,
    ) -> tuple[list[dict[str, Any]], str]:
        """Normalize Writer actions without silently discarding raw proposals."""

        if raw_actions is None:
            raw_actions = []
        if not isinstance(raw_actions, list) or any(
            not isinstance(action, dict) for action in raw_actions
        ):
            return [], "workspace_actions must be one complete list of action objects."
        if any(action.get("type") == "create_visual" for action in raw_actions):
            return [], (
                "In Writer, put the requested figure in visual_request and remove "
                "create_visual from workspace_actions before finishing."
            )
        normalized = normalize_workspace_actions_for_request(raw_actions, request.message)
        scoped = scope_workspace_actions_to_current_resource(
            normalized,
            resource_type="manuscript",
        )
        if len(normalized) != len(raw_actions) or len(scoped) != len(raw_actions):
            return [], (
                "Every workspace action must be authorized by this request and target "
                "the open manuscript. Remove or repair every discarded action before "
                "finishing."
            )
        return scoped, ""

    if request.local_edit:
        emit_agent_event(
            "plan.created",
            label="Plan the manuscript turn",
            detail=(
                "Locate the selected source anchor, draft the bounded rewrite, "
                "then validate it before presenting it."
            ),
            steps=[
                "Inspect the selected source",
                "Draft the exact file edit",
                "Verify the edit anchor",
            ],
        )
        emit_agent_event(
            "tool.started",
            tool="manuscript.propose_edits",
            label="Draft the manuscript response",
            detail=f"Targeting {request.active_path} with an exact, reversible source change.",
        )
    response = None
    raw_response = ""
    data: dict[str, Any] | None = None
    if request.local_edit:
        try:
            response = request_structured_completion(
                request.pool,
                system=context.direct_system_prompt,
                prompt=context.agent_prompt,
                max_tokens=context.max_tokens,
            )
            raw_response = response.text.strip()
            data = _writer_json_object(raw_response)
        except ProviderError:
            # A temporary failure of the selected model must not abort a grounded
            # Writer turn. Continue through the bounded formatter below. Explicit
            # cancellation is a separate exception and remains terminal.
            pass
    else:
        agent_pool = _WriterAgentPool(
            request.pool,
            legacy_system=context.direct_system_prompt,
            legacy_prompt=context.agent_prompt,
            legacy_max_tokens=context.max_tokens,
        )
        citation_receipts: set[str] = set()

        def compile_candidate(arguments: dict[str, Any]) -> AgentToolResult:
            """Validate and compile exactly one edit onto the staged candidate."""

            nonlocal pending_step_id, staged_edits, sequential_edit_contract, no_change_receipts
            # Once the agent starts staging an exact candidate, the final
            # payload must account for it even if the wording classifier did
            # not recognize the original edit request. This never applies it.
            if request.candidate_compiler is not None:
                sequential_edit_contract = True
            step_id = str(arguments.get("step_id") or "").strip()[:80]
            raw_edit = arguments.get("edit")
            if not step_id or not isinstance(raw_edit, dict):
                repair_state.require(
                    "Provide one exact manuscript edit, then validate it with compile_candidate.",
                    _WRITER_EDIT_REPAIR_TOOLS,
                )
                return AgentToolResult(
                    output={
                        "status": "rejected",
                        "staged_count": len(staged_edits),
                    },
                    summary="This candidate step requires one named exact source edit.",
                    success=False,
                )
            if pending_step_id and step_id != pending_step_id:
                repair_state.require(
                    "Correct the current manuscript edit with read_file or search_project, "
                    "then retry its stable step_id with compile_candidate.",
                    _WRITER_EDIT_REPAIR_TOOLS,
                )
                return AgentToolResult(
                    output={
                        "status": "retry_required",
                        "retry_step_id": pending_step_id,
                        "staged_count": len(staged_edits),
                    },
                    summary=("Correct the current manuscript change before starting another one."),
                    success=False,
                )
            if step_id in staged_step_ids:
                return AgentToolResult(
                    output={
                        "status": "already_staged",
                        "staged_count": len(staged_edits),
                        "step_id": step_id,
                    },
                    summary=(
                        "That manuscript change is already validated in the staged candidate."
                    ),
                    success=False,
                )

            receipts = identity_outcome(
                {
                    "edits": [raw_edit],
                    "visual_request": None,
                    "workspace_actions": [],
                }
            )
            if receipts:
                no_change_receipts = receipts
                return AgentToolResult(
                    output={
                        "status": "unchanged",
                        "edit_count": 0,
                        "path": raw_edit["path"],
                    },
                    summary=(
                        "The proposed wording is identical to the existing passage. "
                        "No edit was staged."
                    ),
                    success=True,
                )
            # A later real or invalid edit invalidates the earlier identity
            # receipt; it cannot excuse an outstanding correction.
            no_change_receipts = []
            raw_candidate = [*staged_edits, dict(raw_edit)]
            candidate_data = {
                "reply": "Candidate compile",
                "edits": raw_candidate,
                "visual_request": None,
                "workspace_actions": [],
            }
            validated = _validated_writer_edits(
                candidate_data,
                project_files=request.project_files,
                active_path=request.active_path,
                known_citations=context.known_citations,
                known_assets=context.known_assets,
                allow_new_references=True,
                rewrite_request=request.rewrite_request,
            )
            applicable = [edit for edit in validated if edit.get("applicable")]
            if len(validated) != len(raw_candidate) or len(applicable) != len(raw_candidate):
                pending_step_id = step_id
                repair_state.require(
                    "The evidence is already available. Read the exact manuscript target "
                    "with read_file or search_project, then retry this same change with "
                    "compile_candidate.",
                    _WRITER_EDIT_REPAIR_TOOLS,
                )
                failed_edit = validated[-1] if len(validated) > len(staged_edits) else {}
                return AgentToolResult(
                    output={
                        "status": "rejected",
                        "edit": failed_edit,
                        "retry_step_id": step_id,
                        "staged_count": len(staged_edits),
                    },
                    summary=(
                        "The current source anchor is missing, ambiguous or unsafe. "
                        "Correct this same manuscript change and retry it."
                    ),
                    success=False,
                )
            if request.candidate_compiler is None:
                pending_step_id = step_id
                repair_state.require(
                    "Keep the exact manuscript edit and retry compile_candidate when "
                    "candidate compilation is available.",
                    {"compile_candidate"},
                )
                return AgentToolResult(
                    output={
                        "status": "unavailable",
                        "retry_step_id": step_id,
                        "staged_count": len(staged_edits),
                    },
                    summary="Candidate compilation is not available in this execution path.",
                    success=False,
                )
            canonical_candidate = canonical_edits(applicable)
            signature = edit_signature(canonical_candidate)
            verification = compiled_edits.get(signature)
            transient_compile_failure = False
            if verification is None:
                try:
                    verification = dict(request.candidate_compiler(applicable))
                except LLMCancelledError:
                    raise
                except Exception:  # noqa: BLE001 - staged compilation fails closed
                    transient_compile_failure = True
                    verification = {
                        "status": "failed",
                        "errors": ["Candidate compilation was unavailable."],
                        "log_tail": "",
                    }
                if not transient_compile_failure:
                    compiled_edits[signature] = verification
            passed = str(verification.get("status") or "").casefold() == "passed"
            if not passed:
                pending_step_id = step_id
                repair_state.require(
                    "Inspect the manuscript source and compile diagnostics, correct this "
                    "same edit, then retry it with compile_candidate.",
                    _WRITER_COMPILE_REPAIR_TOOLS,
                )
                raw_errors = verification.get("errors")
                diagnostics = (
                    "; ".join(
                        str(error.get("message") or error)
                        if isinstance(error, dict)
                        else str(error)
                        for error in raw_errors[:3]
                    )
                    if isinstance(raw_errors, list)
                    else ""
                )
                diagnostic_suffix = f" Diagnostics: {diagnostics}." if diagnostics else ""
                return AgentToolResult(
                    output={
                        **verification,
                        "retry_step_id": step_id,
                        "staged_count": len(staged_edits),
                    },
                    summary=(
                        "The current manuscript change did not compile. Correct this "
                        "same change and retry the cumulative candidate." + diagnostic_suffix
                    ),
                    success=False,
                    retryable=transient_compile_failure,
                )

            staged_edits = canonical_candidate
            staged_step_ids.append(step_id)
            pending_step_id = ""
            repair_state.clear()
            remaining_markers = 0
            if context.template_cleanup_contract:
                current_structure = _manuscript_structure_report(
                    _project_after_writer_edits(request.project_files, staged_edits)
                )
                remaining_markers = len(
                    _remaining_cleanup_markers(
                        context.initial_structure_report,
                        current_structure,
                        strict_weak_cleanup=context.strict_placeholder_cleanup,
                    )
                )
            return AgentToolResult(
                output={
                    **verification,
                    "edit_count": len(staged_edits),
                    "step_id": step_id,
                    "path": staged_edits[-1]["path"],
                    "compile_status": "passed",
                    "remaining_boilerplate_markers": remaining_markers,
                },
                summary=(
                    f"Validated manuscript change {len(staged_edits)} and compiled the "
                    "cumulative candidate."
                    + (
                        f" {remaining_markers} template marker"
                        f"{'s' if remaining_markers != 1 else ''} remain."
                        if context.template_cleanup_contract
                        else ""
                    )
                ),
                success=True,
            )

        def stage_final_edit_batch(raw_edits: list[Any]) -> AgentToolResult:
            """Sequentially stage a terminal batch from legacy or recovery output."""

            if len(raw_edits) > MAX_WRITER_EDITS:
                return AgentToolResult(
                    output={"status": "rejected", "staged_count": len(staged_edits)},
                    summary=(
                        "The manuscript proposal is too broad for one atomic review set. "
                        "Split it into bounded section-level changes."
                    ),
                    success=False,
                )
            if len(raw_edits) < len(staged_edits):
                return AgentToolResult(
                    output={"status": "mismatch", "staged_count": len(staged_edits)},
                    summary=(
                        "The final proposal omitted a manuscript change that was already validated."
                    ),
                    success=False,
                )
            raw_prefix = canonical_edits(
                [item for item in raw_edits[: len(staged_edits)] if isinstance(item, dict)]
            )
            if edit_signature(raw_prefix) != edit_signature(staged_edits):
                return AgentToolResult(
                    output={"status": "mismatch", "staged_count": len(staged_edits)},
                    summary=(
                        "The final proposal changed a manuscript edit that was already validated."
                    ),
                    success=False,
                )

            for index in range(len(staged_edits), len(raw_edits)):
                raw_edit = raw_edits[index]
                step_id = pending_step_id or f"final-edit-{index + 1}"
                path = (
                    str(raw_edit.get("path") or request.active_path)
                    if isinstance(raw_edit, dict)
                    else request.active_path
                )
                event_input = {
                    "change": index + 1,
                    "path": path,
                }
                emit_agent_event(
                    "tool.started",
                    tool="manuscript.compile_candidate",
                    label=f"Validate manuscript change {index + 1}",
                    detail=(
                        "Checking this exact source edit together with the manuscript "
                        "changes already validated."
                    ),
                    input=event_input,
                )
                result = compile_candidate(
                    {
                        "step_id": step_id,
                        "edit": raw_edit,
                    }
                )
                emit_agent_event(
                    "tool.completed" if result.success else "tool.failed",
                    tool="manuscript.compile_candidate",
                    label=result.summary,
                    detail=result.summary,
                    input=event_input,
                    output=safe_event_value(result.output),
                    result_count=1 if result.success else 0,
                )
                if not result.success:
                    return result
            return AgentToolResult(
                output={
                    "status": "passed",
                    "staged_count": len(staged_edits),
                },
                summary="The cumulative manuscript candidate is validated.",
            )

        def compile_candidate_preflight(
            arguments: dict[str, Any],
        ) -> AgentToolResult | None:
            """Keep staged edits on manuscript paths and the active repair step."""

            raw_edit = arguments.get("edit")
            raw_path = str(raw_edit.get("path") or "").strip() if isinstance(raw_edit, dict) else ""
            if raw_path and _EVIDENCE_HANDLE.fullmatch(raw_path):
                return AgentToolResult(
                    output={
                        "status": "project_path_required",
                        "provided_kind": "evidence_handle",
                        "required_tools": ["search_project", "read_file"],
                    },
                    summary=(
                        "An edit path must name a manuscript project file. Locate the "
                        "target with search_project or read_file, then compile that edit."
                    ),
                    success=False,
                    error_code="wrong_tool",
                )
            return repair_state.preflight("compile_candidate")

        agent_tools = list(
            _writer_agent_tools(
                request.project_files,
                request.active_path,
                structure_receipts=structure_receipts,
                repair_state=repair_state,
                evidence_tools_available=not request.project_only_rewrite,
            )
        )
        if not request.project_only_rewrite:
            agent_tools.extend(
                _writer_evidence_tools(
                    works=request.works,
                    citations=request.citations,
                    attachments=request.attachments,
                    datasets=request.datasets,
                    interview_evidence=request.interview_evidence,
                    survey_evidence=request.survey_evidence,
                    citation_receipts=citation_receipts,
                    source_read_receipts=source_read_receipts,
                    repair_state=repair_state,
                    project_paths=request.project_files,
                )
            )
        if request.candidate_compiler is not None:
            agent_tools.append(
                AgentTool(
                    name="compile_candidate",
                    label="Compile candidate manuscript",
                    description=(
                        "Validate the next exact logical source edit and compile it "
                        "together with the manuscript changes already validated."
                    ),
                    input_schema={
                        "type": "object",
                        "properties": {
                            "step_id": {
                                "type": "string",
                                "minLength": 1,
                                "maxLength": 200,
                            },
                            "edit": {
                                "type": "object",
                                "properties": {
                                    "path": {
                                        "type": "string",
                                        "minLength": 1,
                                        "maxLength": 1_000,
                                    },
                                    "find": {
                                        "type": "string",
                                        "minLength": 1,
                                        "maxLength": _MAX_FILE,
                                    },
                                    "replace": {
                                        "type": "string",
                                        "maxLength": _MAX_PROJECT,
                                    },
                                },
                                "required": ["path", "find", "replace"],
                                "additionalProperties": False,
                            },
                        },
                        "required": ["step_id", "edit"],
                        "additionalProperties": False,
                    },
                    handler=compile_candidate,
                    max_calls=32,
                    allow_repeated=True,
                    effect="staged",
                    preflight=compile_candidate_preflight,
                )
            )

        def validate_agent_final(payload: dict[str, Any]) -> AgentFinalValidation:
            nonlocal minimum_repair_edit_count
            nonlocal sequential_final_accepted, staged_edits
            nonlocal no_change_receipts, no_change_terminal, empty_finish_attempts
            try:
                normalized = _writer_json_object(json.dumps(payload, ensure_ascii=False))
            except (TypeError, ValueError):
                normalized = None
            if normalized is None:
                if (
                    sequential_edit_contract
                    and staged_edits
                    and not pending_step_id
                    and compiled_candidate_passed(staged_edits)
                ):
                    # The exact staged patch is already server-validated and compiled.
                    # A provider sometimes emits a useful public update but leaves the
                    # terminal `final` object empty. Bind only the trusted staged actions
                    # and close with deterministic review copy instead of sending the
                    # model through repeated read/compile cycles.
                    normalized = {
                        "reply": (
                            "Der exakte Manuskriptvorschlag wurde erfolgreich kompiliert "
                            "und ist zur Prüfung bereit."
                            if request.response_language.lower().startswith("de")
                            else "The exact manuscript proposal compiled successfully "
                            "and is ready for review."
                        ),
                        "edits": [],
                        "visual_request": None,
                        "workspace_actions": [],
                    }
                else:
                    repair_state.require(
                        "Return the complete Writer proposal, then validate its exact "
                        "manuscript edit with compile_candidate.",
                        _WRITER_EDIT_REPAIR_TOOLS,
                    )
                    return AgentFinalValidation(
                        False,
                        {},
                        "The final payload must contain a string reply and the Writer "
                        "fields edits, visual_request and workspace_actions.",
                    )
            # Direct legacy Writer payloads still pass through the same exact
            # anchor and cumulative compile sequence before completion.
            unread_datasets = sorted(context.required_dataset_handles - source_read_receipts)
            if unread_datasets:
                return AgentFinalValidation(
                    False,
                    normalized,
                    "Read the exact linked dataset profile with read_source before "
                    "claiming values, missingness, row identities or conclusions. "
                    "The dataset catalog and previous replies contain no usable values. "
                    "Unread handles: " + ", ".join(unread_datasets),
                )
            legacy_final = agent_pool.last_was_legacy
            raw_edits = normalized.get("edits")
            receipt_payload = normalized
            if raw_edits == [] and no_change_receipts:
                receipt_payload = {**normalized, "edits": no_change_receipts}
            receipts = identity_outcome(receipt_payload)
            if receipts:
                no_change_receipts = receipts
                no_change_terminal = True
                return AgentFinalValidation(
                    True,
                    unchanged_payload(True),
                    completion_label="Manuscript unchanged",
                    completion_detail=(
                        "The proposed wording matches existing source. "
                        "No edit or approval is needed."
                    ),
                )
            identity_only = (
                bool(raw_edits)
                and isinstance(raw_edits, list)
                and all(
                    isinstance(edit, dict)
                    and isinstance(edit.get("find"), str)
                    and edit.get("find") == edit.get("replace")
                    for edit in raw_edits
                )
            )
            bounded_rewrite = request.rewrite_request is not None or request.project_only_rewrite
            if (
                not staged_edits
                and not pending_step_id
                and not repair_state.active
                and normalized.get("visual_request") is None
                and normalized.get("workspace_actions") == []
                and (identity_only or (bounded_rewrite and raw_edits == []))
            ):
                empty_finish_attempts += 1
                if identity_only or empty_finish_attempts >= 2:
                    # This is a neutral failed outcome, not verification of an
                    # empty model claim. Do not spend the full loop repeatedly
                    # demanding a change which the model refuses to propose.
                    no_change_terminal = False
                    return AgentFinalValidation(
                        True,
                        unchanged_payload(False),
                        completion_label="No manuscript change prepared",
                        completion_detail=(
                            "No verified edit proposal is available. "
                            "The manuscript remains unchanged."
                        ),
                    )
                return AgentFinalValidation(
                    False,
                    normalized,
                    "An empty edits list is not a verified outcome. Inspect the exact "
                    "target. If your proposed wording is identical, return the unique "
                    "path/find/replace pair with find equal to replace as a no-change "
                    "receipt; otherwise validate the exact real edit. Do not invent a "
                    "change merely to finish.",
                )
            if sequential_edit_contract:
                if isinstance(raw_edits, list) and raw_edits:
                    staged_result = stage_final_edit_batch(raw_edits)
                    if not staged_result.success:
                        return AgentFinalValidation(
                            False,
                            normalized,
                            staged_result.summary,
                        )
                    normalized["edits"] = list(staged_edits)
                    raw_edits = normalized["edits"]
                elif isinstance(raw_edits, list) and staged_edits and not pending_step_id:
                    # A compact terminal payload does not need to repeat potentially
                    # long replacements. The server binds it to the exact staged set.
                    normalized["edits"] = list(staged_edits)
                    raw_edits = normalized["edits"]
                if pending_step_id:
                    if not repair_state.active:
                        repair_state.require(
                            "Correct the current manuscript edit and retry it with "
                            "compile_candidate.",
                            _WRITER_EDIT_REPAIR_TOOLS,
                        )
                    return AgentFinalValidation(
                        False,
                        normalized,
                        "The current manuscript change still needs correction. Retry that "
                        "same staged edit and compile it successfully before finishing.",
                    )
            validated = _validated_writer_edits(
                normalized,
                project_files=request.project_files,
                active_path=request.active_path,
                known_citations=context.known_citations,
                known_assets=context.known_assets,
                allow_new_references=True,
                rewrite_request=request.rewrite_request,
            )
            applicable = [edit for edit in validated if edit.get("applicable")]
            if sequential_edit_contract and edit_signature(
                canonical_edits(applicable)
            ) != edit_signature(staged_edits):
                repair_state.require(
                    "Keep the already compiled manuscript changes unchanged and finish "
                    "with the exact staged edit set.",
                    (),
                )
                return AgentFinalValidation(
                    False,
                    normalized,
                    "The final edit list must exactly match the cumulatively validated "
                    "and compiled staged edits. Do not add, remove or rewrite edits in "
                    "the final payload.",
                )
            if not complete_edit_set_contract(
                normalized,
                validated,
            ):
                repair_state.require(
                    "The evidence is already available. Inspect the exact manuscript "
                    "target with read_file or search_project, repair the source anchor, "
                    "then validate the edit with compile_candidate.",
                    _WRITER_EDIT_REPAIR_TOOLS,
                )
                staged_target_count = len(raw_edits) if isinstance(raw_edits, list) else 0
                valid_staged_prefix = (
                    isinstance(raw_edits, list)
                    and len(validated) == len(raw_edits)
                    and all(edit.get("applicable") is True for edit in validated)
                )
                if (
                    minimum_repair_edit_count >= 2
                    and staged_target_count < minimum_repair_edit_count
                    and valid_staged_prefix
                ):
                    missing_target_count = minimum_repair_edit_count - staged_target_count
                    return AgentFinalValidation(
                        False,
                        normalized,
                        f"{missing_target_count} explicitly requested manuscript target"
                        f"{'s still need' if missing_target_count != 1 else ' still needs'} "
                        "a validated source edit. Keep the already staged changes and "
                        "validate the missing target before finishing.",
                    )
                if isinstance(raw_edits, list) and context.explicit_edit_target_count >= 2:
                    minimum_repair_edit_count = max(
                        minimum_repair_edit_count,
                        min(
                            MAX_WRITER_EDITS,
                            len(raw_edits),
                            context.explicit_edit_target_count,
                        ),
                    )
                details = [
                    (
                        f"{edit.get('path')}: occurrences={edit.get('occurrences')}; "
                        + "; ".join(str(error) for error in edit.get("integrity_errors") or [])
                    ).rstrip("; ")
                    for edit in validated[:3]
                ]
                suffix = f" Current validation: {' | '.join(details)}." if details else ""
                return AgentFinalValidation(
                    False,
                    normalized,
                    "Every proposed source edit must have a unique existing source anchor "
                    "and pass the integrity checks. Inspect the targets with read_file or "
                    "search_project, then repair the complete edit set before finishing."
                    f"{suffix}",
                )

            if context.require_named_target_coverage:
                covered_targets = _writer_edit_target_coverage(
                    applicable,
                    request.project_files,
                )
                missing_targets = sorted(context.requested_edit_targets - covered_targets)
                if missing_targets:
                    return AgentFinalValidation(
                        False,
                        normalized,
                        "Missing explicitly requested manuscript targets: "
                        + ", ".join(missing_targets)
                        + ". Keep the already staged changes and validate an edit for "
                        "each missing target before finishing.",
                    )

            if context.template_cleanup_contract:
                projected_structure = _manuscript_structure_report(
                    _project_after_writer_edits(request.project_files, applicable)
                )
                remaining_markers = _remaining_cleanup_markers(
                    context.initial_structure_report,
                    projected_structure,
                    strict_weak_cleanup=context.strict_placeholder_cleanup,
                )
                if remaining_markers:
                    locations = ", ".join(
                        f"{marker.get('path')}:{marker.get('line')} ({marker.get('kind')})"
                        for marker in remaining_markers[:6]
                        if isinstance(marker, dict)
                    )
                    return AgentFinalValidation(
                        False,
                        normalized,
                        f"{len(remaining_markers)} template or placeholder marker"
                        f"{'s remain' if len(remaining_markers) != 1 else ' remains'} "
                        "in the cumulative candidate"
                        + (f": {locations}." if locations else ".")
                        + " Keep the compiled staged changes, replace or delete the "
                        "remaining scaffold blocks with exact source edits, and compile "
                        "each next logical change before finishing.",
                    )

            # The accepted terminal payload contains only server-normalized actions.
            # Invalid raw edit, visual or workspace dictionaries must not survive as a
            # side channel around deterministic anchor and authorization checks.
            normalized["edits"] = [
                {
                    "path": str(edit.get("path") or request.active_path),
                    "find": str(edit.get("find") or ""),
                    "replace": str(edit.get("replace") or ""),
                }
                for edit in applicable
            ]
            canonical_visual, visual_validation_error = normalize_visual_candidate(
                normalized.get("visual_request")
            )
            if visual_validation_error:
                return AgentFinalValidation(
                    False,
                    normalized,
                    visual_validation_error,
                )
            normalized["visual_request"] = canonical_visual
            canonical_workspace_actions, workspace_validation_error = (
                normalize_writer_workspace_candidates(normalized.get("workspace_actions"))
            )
            if workspace_validation_error:
                return AgentFinalValidation(
                    False,
                    normalized,
                    workspace_validation_error,
                )
            normalized["workspace_actions"] = canonical_workspace_actions
            has_visual = canonical_visual is not None
            has_workspace_action = bool(canonical_workspace_actions)
            if context.visual_outcome_requested and not has_visual:
                return AgentFinalValidation(
                    False,
                    normalized,
                    "This Writer request requires a grounded visual_request. Inspect the "
                    "available evidence, then provide that renderer request before "
                    "finishing.",
                )
            if (
                _requests_manuscript_mutation(request.message)
                and not has_visual
                and not has_workspace_action
                and not applicable
            ):
                repair_state.require(
                    "Read the exact manuscript target with read_file or search_project, "
                    "then validate the corrected edit with compile_candidate.",
                    _WRITER_EDIT_REPAIR_TOOLS,
                )
                details = [
                    (
                        f"{edit.get('path')}: occurrences={edit.get('occurrences')}; "
                        + "; ".join(str(error) for error in edit.get("integrity_errors") or [])
                    ).rstrip("; ")
                    for edit in validated[:3]
                ]
                suffix = f" Current validation: {' | '.join(details)}." if details else ""
                return AgentFinalValidation(
                    False,
                    normalized,
                    "The request requires at least one exact edit proposal with a unique "
                    "existing source anchor. Inspect the target with read_file or "
                    f"search_project, then correct the final payload.{suffix}",
                )
            introduced_citations = {
                key
                for edit in applicable
                for key in (
                    _citation_keys(str(edit.get("replace") or ""))
                    - _citation_keys(str(edit.get("find") or ""))
                )
            }
            unread_citations = sorted(introduced_citations - citation_receipts)
            if unread_citations and not legacy_final:
                return AgentFinalValidation(
                    False,
                    normalized,
                    "Read or search a supporting passage before introducing these citation "
                    "keys: "
                    + ", ".join(unread_citations)
                    + ". A catalog entry alone is not evidence.",
                )
            if request.candidate_compiler is not None and applicable:
                signature = edit_signature(applicable)
                verification = compiled_edits.get(signature)
                if verification is None and legacy_final:
                    verification = compile_exact_candidate(applicable)
                if verification is None:
                    repair_state.require(
                        "The evidence is already available. Compile the exact manuscript "
                        "edit with compile_candidate before finishing.",
                        {"compile_candidate"},
                    )
                    return AgentFinalValidation(
                        False,
                        normalized,
                        "Compile this exact edit set with compile_candidate, observe the "
                        "result, and only then finish with the same verified edits.",
                    )
                if str(verification.get("status") or "").casefold() != "passed":
                    repair_state.require(
                        "Inspect the compile diagnostics and manuscript source, correct "
                        "the edit, then retry compile_candidate.",
                        _WRITER_COMPILE_REPAIR_TOOLS,
                    )
                    raw_errors = verification.get("errors")
                    error_details = []
                    if isinstance(raw_errors, list):
                        for error in raw_errors[:3]:
                            if isinstance(error, dict):
                                line = error.get("line")
                                message_text = str(error.get("message") or error).strip()
                                error_details.append(
                                    f"line {line}: {message_text}"
                                    if line not in (None, "")
                                    else message_text
                                )
                            else:
                                error_details.append(str(error).strip())
                    log_tail = str(verification.get("log_tail") or "").strip()[-800:]
                    diagnostics = "; ".join(item for item in error_details if item)
                    if log_tail:
                        diagnostics = f"{diagnostics}; log: {log_tail}".strip("; ")
                    suffix = f" Diagnostics: {diagnostics}" if diagnostics else ""
                    return AgentFinalValidation(
                        False,
                        normalized,
                        "The exact proposed edit set did not compile. Inspect the compile "
                        "errors, repair the source proposal, and compile the corrected "
                        f"set before finishing.{suffix}",
                    )
            if (
                request.interview_evidence
                and _requests_manuscript_mutation(request.message)
                and not _has_requested_interview_attribution(
                    request.message,
                    applicable,
                    request.interview_evidence,
                    request.project_files,
                )
            ):
                if sequential_edit_contract:
                    rollback_staged_interview_attribution()
                return AgentFinalValidation(
                    False,
                    normalized,
                    "The proposed edit does not preserve the explicitly requested "
                    "interview quote, speaker or timestamp from the linked evidence.",
                )
            sequential_final_accepted = True
            repair_state.clear()
            return AgentFinalValidation(True, normalized)

        iterative_scope_instruction = (
            "The initial context contains only the manuscript project manifest and safe "
            "source anchors. This bounded rewrite does not expose linked evidence or "
            "evidence handles. Use only read_file or search_project to locate the prose, "
            "then validate the proposal with compile_candidate. "
            if request.project_only_rewrite
            else (
                "The initial manuscript source context is a file and evidence catalog. "
                "Choose the read-only project and evidence tools whenever exact source, "
                "cross-file structure, facts or citations are needed. A citation may be "
                "introduced only after its passage was read or returned by evidence "
                "search. For broad or cross-file requests, inspect every relevant file "
                "or evidence source needed to cover the requested scope. "
            )
        )
        runner = AgentRunner(
            agent_pool,
            workspace="manuscript",
            instructions=(
                context.system_prompt
                + " ITERATIVE AGENT MODE: "
                + iterative_scope_instruction
                + "Observe each result before deciding the next step. One valid edit is "
                "not proof that a multi-part request is complete. "
                "For a full draft based on an initial template, or whenever the author "
                "mentions boilerplate or placeholders, call inspect_document_structure "
                "first and use its remaining-marker count as a completion condition. "
                "Do not claim template cleanup while a reported marker remains. When "
                "compile_candidate "
                "is available, validate exactly one logical edit per call. Keep one stable "
                "step_id while correcting that edit, wait for its successful cumulative "
                "compile, and only then start the next edit. After staging, finish with "
                "an empty edits list so the server can bind the exact staged candidate; "
                "if edits are included, they must match the staged set exactly. Never "
                "append an unvalidated batch in the final payload. During this loop use the "
                "controller's action envelope; put the complete Writer JSON object inside "
                "`final` only "
                "after the requested scope, grounding and validation checks are satisfied."
            ),
            tools=agent_tools,
            limits=AgentLimits(
                max_iterations=64,
                max_tool_calls=48,
                max_consecutive_failures=8,
                observation_chars=40_000,
                decision_tokens=context.max_tokens,
                max_seconds=1800,
            ),
            final_validator=validate_agent_final,
            public_update_filter=lambda value: (
                "Ich prüfe die aktuell verknüpften Daten."
                if context.required_dataset_handles
                and request.response_language.lower().startswith("de")
                else "I am checking the currently linked data."
                if context.required_dataset_handles
                else _writer_public_update(
                    value,
                    response_language=request.response_language,
                    project_only=request.project_only_rewrite,
                )
            ),
            plan_steps=(
                "Inspect the relevant manuscript files",
                "Draft grounded review proposals",
                "Validate exact anchors and attribution",
            ),
        )
        try:
            result = runner.run(request=request.message, context=context.iterative_context)
            raw_response = agent_pool.last_text
            iterative_tools_used = [
                observation.name
                for observation in result.observations
                if observation.kind == "tool" and observation.executed
            ]
            iterative_tools_used.extend(
                ["manuscript.agent_tool"] * max(0, result.tool_calls - len(iterative_tools_used))
            )
            if result.completed:
                data = result.final
        except _WriterAgentProtocolFallback as exc:
            raw_response = exc.raw_response
        except ProviderError:
            # Preserve the existing answer-only safety nets when the selected
            # model route is temporarily unavailable.
            pass
    if data is None:
        emit_agent_event(
            "tool.progress",
            tool="manuscript.propose_edits",
            label="Validate the structured manuscript proposal",
            detail="Preparing the manuscript proposal in the required structured format.",
        )
        # A valid answer is often present but wrapped in reasoning prose.
        # Retry the original grounded request once with an explicit
        # format-recovery instruction. We do not pass the unverified raw
        # output back to the model and never salvage proposed edits from
        # arbitrary text.
        data = recover_structured_object(
            request.pool,
            system=context.direct_system_prompt,
            prompt=context.agent_prompt,
            max_tokens=context.max_tokens,
            required_keys=_WRITER_RESPONSE_KEYS,
        )
        if data is None:
            partial_reply = extract_complete_string_field(
                raw_response,
                field_names=("reply",),
            )
            if partial_reply:
                emit_agent_event(
                    "tool.progress",
                    tool="manuscript.propose_edits",
                    label="Keep the completed explanation",
                    detail=(
                        "The completed explanation remains available while the source "
                        "changes await a fully validated proposal."
                    ),
                )
                data = {
                    "reply": partial_reply,
                    "edits": [],
                    "visual_request": None,
                    "workspace_actions": [],
                }
        if data is None:
            emit_agent_event(
                "tool.progress",
                tool="manuscript.propose_edits",
                label="Prepare the manuscript answer",
                detail="Preparing a grounded answer from the available manuscript context.",
            )
            data = recover_action_free_answer(
                request.pool,
                system=context.direct_system_prompt,
                prompt=context.agent_prompt,
                max_tokens=context.max_tokens,
                answer_key="reply",
                empty_fields={
                    "edits": [],
                    "visual_request": None,
                    "workspace_actions": [],
                },
            )
        if data is None:
            emit_agent_event(
                "tool.failed",
                tool="manuscript.propose_edits",
                label="Manuscript proposal needs attention",
                detail="A verified manuscript proposal is not available for this request.",
            )
            return AssistantTurn(
                reply=structured_response_failure(request.response_language),
                workspace_actions=[],
            )
    # A formatting retry or legacy response must not bypass the source-read
    # requirement or preserve ungrounded prose from an aborted agent attempt.
    if context.required_dataset_handles - source_read_receipts:
        return AssistantTurn(
            reply=(
                "Ich konnte die aktuell verknüpften Daten für diese Antwort nicht "
                "vollständig prüfen. Bitte versuche die Datenfrage erneut; es wurden "
                "keine Werte übernommen und das Manuskript ist unverändert."
                if request.response_language.lower().startswith("de")
                else "I could not fully inspect the currently linked data for this answer. "
                "Please retry the data question; no values were adopted and the manuscript "
                "is unchanged."
            ),
            tools_used=tuple(iterative_tools_used),
        )
    if no_change_terminal is not None:
        return finish_without_changes(no_change_terminal)
    # The bounded local and structured recovery paths use the same source
    # identity rule, without entering any forced-edit repair/coverage passes.
    direct_identity = identity_outcome(data)
    if direct_identity:
        no_change_receipts = direct_identity
        return finish_without_changes(True)
    if (
        not request.local_edit
        and _requests_manuscript_mutation(request.message)
        and not isinstance(data.get("visual_request"), dict)
        and not (
            isinstance(data.get("edits"), list)
            and any(isinstance(item, dict) for item in data["edits"])
        )
    ):
        # A common novice flow is "use the interview stuff I linked and write
        # the findings here". Some providers acknowledge that request in prose
        # but omit the edit entirely, which leaves the author with no next
        # action. Retry once against the exact same grounded context and require
        # an applicable manuscript proposal. The original answer remains the
        # fallback if the provider still cannot satisfy the contract.
        edit_completion = try_completion(
            request.pool,
            system=(
                context.direct_system_prompt
                + " EDIT COMPLETION: The user clearly asked to modify the current "
                "manuscript. Your previous response deferred or omitted the required "
                "edit. Answer again now with at least one exact, file-scoped edit "
                "grounded in the supplied source. If linked evidence is available, "
                "use it and state bounded limitations. Do not create replacement "
                "surveys, interviews, datasets or manuscripts. An edit in this "
                "response is only a proposal. If the author asked to confirm before "
                "application, return the concrete proposal now because the client "
                "will hold it for explicit confirmation."
            ),
            prompt=context.agent_prompt,
            max_tokens=context.max_tokens,
        )
        recovered_edit = (
            _writer_json_object(edit_completion.text.strip())
            if edit_completion is not None
            else None
        )
        if (
            recovered_edit is not None
            and isinstance(recovered_edit.get("edits"), list)
            and any(isinstance(item, dict) for item in recovered_edit["edits"])
        ):
            data = recovered_edit
    reply = str(data.get("reply", "")).strip() or "Done."
    edits = _validated_writer_edits(
        data,
        project_files=request.project_files,
        active_path=request.active_path,
        known_citations=context.known_citations,
        known_assets=context.known_assets,
        allow_new_references=not request.local_edit,
        rewrite_request=request.rewrite_request,
    )
    edit_set_validation_error = not complete_edit_set_contract(data, edits)
    if (
        not request.local_edit
        and _requests_manuscript_mutation(request.message)
        and edit_set_validation_error
    ):
        anchor_catalog = _edit_anchor_catalog(request.project_files, request.active_path)
        anchor_repair = try_completion(
            request.pool,
            system=(
                context.direct_system_prompt
                + " EDIT REPAIR: At least one proposed edit did not pass validation. "
                "Return the complete Writer JSON again. Copy every find value "
                "character-for-character from one of the ALLOWED EDIT ANCHORS in the "
                "user prompt, including exact LaTeX commands and punctuation. Never "
                "paraphrase or invent a find value. To insert new content, repeat the "
                "chosen anchor unchanged inside replace and add the content before or "
                "after it. Address the EDIT VALIDATION FINDINGS as well: remove any "
                "unsupported numbers or invented individual case outcomes. Preserve "
                "only information supported by the source and the author's request. "
                "Do not create replacement artifacts."
            ),
            prompt=(
                context.agent_prompt
                + "\n\nEDIT VALIDATION FINDINGS:\n"
                + "\n".join(
                    str(error) for edit in edits for error in edit.get("integrity_errors", [])
                )
                + "\n\nALLOWED EDIT ANCHORS (copy one complete path/find pair "
                "exactly; these are raw source without line numbers):\n" + anchor_catalog
            ),
            max_tokens=context.max_tokens,
        )
        repaired_data = (
            _writer_json_object(anchor_repair.text.strip()) if anchor_repair is not None else None
        )
        if repaired_data is not None:
            repaired_edits = _validated_writer_edits(
                repaired_data,
                project_files=request.project_files,
                active_path=request.active_path,
                known_citations=context.known_citations,
                known_assets=context.known_assets,
                allow_new_references=not request.local_edit,
                rewrite_request=request.rewrite_request,
            )
            if complete_applicable_edit_set(repaired_data, repaired_edits):
                data = repaired_data
                reply = str(data.get("reply", "")).strip() or reply
                edits = repaired_edits
                edit_set_validation_error = False
    if (
        not request.local_edit
        and _requests_manuscript_mutation(request.message)
        and not any(edit.get("applicable") for edit in edits)
    ):
        # A provider can acknowledge a destructive request yet incorrectly
        # defer the *proposal* until after confirmation. The UI already holds
        # every proposal for explicit author review, so return one exact,
        # bounded section deletion when the target is unambiguous. This never
        # applies the change and never guesses an unnamed section.
        deletion = _deterministic_section_deletion(
            request.message,
            request.project_files,
            request.active_path,
        )
        if deletion is not None:
            deletion_edits = _validated_writer_edits(
                {"edits": [deletion]},
                project_files=request.project_files,
                active_path=request.active_path,
                known_citations=context.known_citations,
                known_assets=context.known_assets,
                allow_new_references=True,
                rewrite_request=request.rewrite_request,
            )
            if any(edit.get("applicable") for edit in deletion_edits):
                edits = deletion_edits
                data = payload_with_validated_edits(data, edits)
                edit_set_validation_error = False
                if request.response_language.lower().startswith("de"):
                    reply = (
                        "Ich habe den exakten Löschvorschlag vorbereitet. Noch wurde "
                        "nichts verändert. Prüfe und bestätige die Änderung im Review."
                    )
                else:
                    reply = (
                        "I prepared the exact deletion proposal. Nothing has been "
                        "changed yet. Review and confirm the change before it is applied."
                    )
    if (
        not request.local_edit
        and request.interview_evidence
        and _requests_manuscript_mutation(request.message)
        and not _has_requested_interview_attribution(
            request.message,
            edits,
            request.interview_evidence,
            request.project_files,
        )
    ):
        requested_attribution = [
            label
            for requested, label in (
                (bool(_INTERVIEW_QUOTE_REQUEST.search(request.message)), "verbatim quote"),
                (bool(_INTERVIEW_SPEAKER_REQUEST.search(request.message)), "speaker"),
                (bool(_INTERVIEW_TIMESTAMP_REQUEST.search(request.message)), "timestamp"),
            )
            if requested
        ]
        attribution_label = ", ".join(requested_attribution)
        attribution_repair = try_completion(
            request.pool,
            system=(
                context.direct_system_prompt
                + " INTERVIEW ATTRIBUTION REPAIR: The author explicitly asked "
                f"to retain these source attributes: {attribution_label}. "
                "Return the complete Writer JSON again with an applicable edit. "
                "Copy every requested attribute exactly from LINKED INTERVIEW EVIDENCE. "
                "When a verbatim quote was requested, keep its wording in the original "
                "language even if the surrounding prose is rewritten. Do not create a "
                "new interview or substitute survey evidence."
            ),
            prompt=context.agent_prompt,
            max_tokens=context.max_tokens,
        )
        repaired_data = (
            _writer_json_object(attribution_repair.text.strip())
            if attribution_repair is not None
            else None
        )
        repair_candidates = edits if complete_applicable_edit_set(data, edits) else []
        if repaired_data is not None:
            repaired_edits = _validated_writer_edits(
                repaired_data,
                project_files=request.project_files,
                active_path=request.active_path,
                known_citations=context.known_citations,
                known_assets=context.known_assets,
                allow_new_references=True,
                rewrite_request=request.rewrite_request,
            )
            repaired_complete = complete_applicable_edit_set(
                repaired_data,
                repaired_edits,
            )
            if repaired_complete:
                repair_candidates = repaired_edits
            if repaired_complete and _has_requested_interview_attribution(
                request.message,
                repaired_edits,
                request.interview_evidence,
                request.project_files,
            ):
                data = repaired_data
                reply = str(data.get("reply", "")).strip() or reply
                edits = repaired_edits
                edit_set_validation_error = False
        if not _has_requested_interview_attribution(
            request.message,
            edits,
            request.interview_evidence,
            request.project_files,
        ):
            repaired_edits = _repair_requested_interview_attribution(
                request.message,
                repair_candidates,
                request.interview_evidence,
            )
            if _has_requested_interview_attribution(
                request.message,
                repaired_edits,
                request.interview_evidence,
                request.project_files,
            ):
                repaired_payload = payload_with_validated_edits(
                    data,
                    repaired_edits,
                )
                validated_repair = _validated_writer_edits(
                    repaired_payload,
                    project_files=request.project_files,
                    active_path=request.active_path,
                    known_citations=context.known_citations,
                    known_assets=context.known_assets,
                    allow_new_references=True,
                    rewrite_request=request.rewrite_request,
                )
                if complete_applicable_edit_set(
                    repaired_payload,
                    validated_repair,
                ):
                    data = repaired_payload
                    edits = validated_repair
                    edit_set_validation_error = False
        if not _has_requested_interview_attribution(
            request.message,
            edits,
            request.interview_evidence,
            request.project_files,
        ):
            # Never offer a fluent but de-grounded rewrite after the user has
            # explicitly requested source-level attribution. The author keeps
            # the current manuscript and can retry without losing evidence.
            edits = []
            if request.response_language.lower().startswith("de"):
                reply = (
                    "Ich konnte keine Änderung erstellen, die die angeforderte "
                    "Interviewzuordnung zuverlässig erhält. Das Manuskript wurde nicht "
                    "verändert."
                )
            else:
                reply = (
                    "I could not prepare an edit that safely preserves the requested "
                    "interview attribution. The manuscript was not changed."
                )
    visual_request, visual_validation_error = normalize_visual_candidate(data.get("visual_request"))
    workspace_actions, workspace_validation_error = normalize_writer_workspace_candidates(
        data.get("workspace_actions")
    )
    workspace_actions = [
        ground_visual_proposal(
            action,
            request=request.message,
            context=context.visual_evidence_context,
        )
        for action in workspace_actions
    ]
    outcome_validation_error = visual_validation_error or workspace_validation_error
    if context.visual_outcome_requested and visual_request is None and not outcome_validation_error:
        outcome_validation_error = (
            "This Writer request requires a grounded visual_request. Inspect the "
            "available evidence and provide that renderer request before finishing."
        )
    if (
        not request.local_edit
        and _requests_manuscript_mutation(request.message)
        and not edits
        and visual_request is None
        and not workspace_actions
    ):
        validated_actions = [
            {
                "operation": "edit_source",
                "path": edit.get("path"),
                "find": edit.get("find"),
                "replace": edit.get("replace"),
                "applicable": edit.get("applicable") is True,
            }
            for edit in edits
        ]
        if visual_request is not None:
            validated_actions.append(
                {
                    "operation": "prepare_visual_request",
                    "kind": visual_request.get("kind"),
                    "prompt": visual_request.get("prompt"),
                }
            )
        validated_actions.extend(workspace_actions)
        coverage = review_action_coverage(
            request.pool,
            workspace="manuscript",
            request=request.message,
            state_summary=(
                f"Active file: {request.active_path}. Project files: {sorted(request.project_files)}. "
                "Exact source anchors available for any missing edit: "
                f"{_edit_anchor_catalog(request.project_files, request.active_path, limit=8)}"
            ),
            validated_actions=validated_actions,
            action_contract=(
                "Only a missing manuscript source edit is allowed here: "
                '{"operation":"edit_source","path":"existing/file.tex",'
                '"find":"one exact unique source anchor","replace":"replacement that '
                'contains the requested change"}. Do not create surveys, interviews, '
                "datasets, manuscripts or unrequested visuals."
            ),
            language=request.response_language,
            max_missing_actions=3,
        )
        if not coverage.complete:
            missing_edits = [
                action
                for action in coverage.missing_actions
                if str(action.get("operation") or "edit_source") == "edit_source"
            ]
            if missing_edits:
                combined = [
                    {
                        "path": edit.get("path"),
                        "find": edit.get("find"),
                        "replace": edit.get("replace"),
                    }
                    for edit in edits
                ] + missing_edits
                completed_edits = _validated_writer_edits(
                    {"edits": combined},
                    project_files=request.project_files,
                    active_path=request.active_path,
                    known_citations=context.known_citations,
                    known_assets=context.known_assets,
                    allow_new_references=not request.local_edit,
                    rewrite_request=request.rewrite_request,
                )
                if len(completed_edits) > len(edits):
                    edits = completed_edits
                    data = payload_with_validated_edits(data, edits)
                    edit_set_validation_error = not complete_edit_set_contract(
                        data,
                        edits,
                    )
    sequential_edit_mismatch = sequential_edit_contract and (
        not sequential_final_accepted
        or bool(pending_step_id)
        or edit_signature(canonical_edits(edits)) != edit_signature(staged_edits)
    )
    edit_set_validation_error = (
        edit_set_validation_error
        or sequential_edit_mismatch
        or not complete_edit_set_contract(data, edits)
    )
    raw_edits = data.get("edits")
    edit_outcome_failed = edit_set_validation_error and (
        _requests_manuscript_mutation(request.message)
        or bool(edits)
        or (isinstance(raw_edits, list) and bool(raw_edits))
    )
    rejected_edit_count = sum(edit.get("applicable") is not True for edit in edits)
    unsupported_rewrite_details = any(
        "unsupported numeric details" in str(error)
        for edit in edits
        for error in edit.get("integrity_errors", [])
    )
    if edit_outcome_failed:
        raw_edit_count = len(raw_edits) if isinstance(raw_edits, list) else 1
        rejected_edit_count = max(rejected_edit_count, max(1, raw_edit_count))
    if edit_set_validation_error or outcome_validation_error:
        # A response is one proposed outcome. Never silently turn an invalid
        # edit, visual or workspace-action set into a smaller task while
        # retaining the model's completion claim.
        edits = []
        visual_request = None
        workspace_actions = []
    else:
        edits = [edit for edit in edits if edit.get("applicable") is True]
    final_verification: dict[str, Any] | None = (
        compiled_edits[next(reversed(compiled_edits))]
        if sequential_edit_contract and compiled_edits
        else None
    )
    if sequential_edit_mismatch and (
        final_verification is None
        or str(final_verification.get("status") or "").casefold() == "passed"
    ):
        final_verification = {
            "status": "rejected",
            "errors": ["The terminal edit set did not match the validated staged candidate."],
            "log_tail": "",
        }
    compile_validation_error = ""
    if (
        sequential_edit_mismatch
        and final_verification is not None
        and str(final_verification.get("status") or "").casefold() not in {"passed", "rejected"}
    ):
        compile_validation_error = (
            "The exact final manuscript patch did not compile. No edit was returned or applied."
        )
    if edits and request.candidate_compiler is not None:
        verification = compile_exact_candidate(edits)
        final_verification = verification
        if verification is None or str(verification.get("status") or "").casefold() != "passed":
            compile_validation_error = (
                "The exact final manuscript patch did not compile. No edit was returned or applied."
            )
            rejected_edit_count += len(edits)
            edits = []
            visual_request = None
            workspace_actions = []
    missing_requested_outcome = (
        (
            _requests_manuscript_mutation(request.message)
            or sequential_edit_contract
            or rejected_edit_count > 0
            or bool(outcome_validation_error)
            or bool(compile_validation_error)
            or context.visual_outcome_requested
        )
        and not edits
        and visual_request is None
        and not workspace_actions
    )
    if missing_requested_outcome:
        if unsupported_rewrite_details:
            reply = (
                "Der Vorschlag enthielt zusätzliche Zahlen oder Fallzuordnungen, die "
                "nicht aus der ursprünglichen Passage hervorgehen. Dein Manuskript "
                "ist unverändert. Bitte versuche die reine Umformulierung erneut "
                "oder ergänze die fehlenden Angaben."
                if request.response_language.lower().startswith("de")
                else "The proposal added numbers or case details not supported by the "
                "original passage. Your manuscript is unchanged. Please retry the "
                "wording-only rewrite or provide the missing details."
            )
        elif compile_validation_error and request.response_language.lower().startswith("de"):
            reply = (
                "Der exakte finale Manuskriptvorschlag ließ sich nicht kompilieren. "
                "Es wurde keine Änderung zurückgegeben oder angewendet."
            )
        elif compile_validation_error:
            reply = compile_validation_error
        elif outcome_validation_error:
            reply = outcome_validation_error
        elif request.response_language.lower().startswith("de"):
            reply = (
                "Ich konnte die gewünschte Änderung nicht sicher der richtigen Passage "
                "zuordnen. Dein Manuskript ist unverändert. Markiere die Passage oder "
                "nenne den Abschnitt und versuche es erneut."
            )
        else:
            reply = (
                "I could not safely match the change to the right passage. Your "
                "manuscript is unchanged. Select the passage or name the section "
                "and try again."
            )
    if request.project_only_rewrite:
        reply = _project_only_reply(
            reply,
            response_language=request.response_language,
        )
    if edits or (visual_request is None and not workspace_actions):
        reply = _clarify_pending_writer_review(
            reply,
            response_language=request.response_language,
            has_edits=bool(edits),
        )
    reply = safe_agent_text(
        reply,
        fallback=(
            "Der geprüfte Manuskriptvorschlag steht zur Durchsicht bereit."
            if request.response_language.lower().startswith("de")
            and (edits or visual_request is not None or workspace_actions)
            else "Ich konnte keine sichere Writer-Antwort übernehmen."
            if request.response_language.lower().startswith("de")
            else "The verified manuscript proposal is ready for review."
            if edits or visual_request is not None or workspace_actions
            else "I could not preserve a safe Writer response."
        ),
    )
    if missing_requested_outcome:
        emit_agent_event(
            "tool.failed",
            tool="manuscript.propose_edits",
            label="Manuscript change needs attention",
            detail=(
                "The proposed rewrite added unsupported details and was not applied."
                if unsupported_rewrite_details
                else f"{rejected_edit_count} proposed change"
                f"{'s' if rejected_edit_count != 1 else ''} could not be matched safely "
                "to the manuscript."
                if rejected_edit_count
                else "The requested manuscript outcome still needs validation."
            ),
            output={
                "status": "rejected",
                "rejected_edits": rejected_edit_count,
                "compile_status": ("failed" if compile_validation_error else "not_requested"),
            },
        )
    else:
        emit_agent_event(
            "tool.completed",
            tool="manuscript.propose_edits",
            label=(
                "Manuscript proposal validated"
                if edits or visual_request is not None or workspace_actions
                else "Manuscript answer prepared"
            ),
            detail=(
                f"{len(edits)} exact source edit{'s' if len(edits) != 1 else ''}, "
                f"{1 if visual_request is not None else 0} visual request and "
                f"{len(workspace_actions)} workspace action"
                f"{'s' if len(workspace_actions) != 1 else ''}."
            ),
            result_count=(
                len(edits) + (1 if visual_request is not None else 0) + len(workspace_actions)
            ),
        )
    emit_change_events(workspace="manuscript", changes=edits, applied=False)
    return AssistantTurn(
        reply=reply,
        edits=edits,
        visual_request=visual_request,
        workspace_actions=workspace_actions,
        verification=final_verification,
        tools_used=tuple(iterative_tools_used),
    )
