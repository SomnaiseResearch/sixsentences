"""The decision of a tool round: routing, guarantees for explicit requests, admission."""

from typing import Any, Literal

from sixsentences_server.agent.actions import (
    normalize_workspace_actions_for_request,
    propose_workspace_actions,
)
from sixsentences_server.agent.search_query import (
    formulate_search_query,
    query_requires_formulation,
)
from sixsentences_server.chat.discovery.constraints import (
    _paper_discovery_search_request,
    paper_discovery_satisfying_works,
)
from sixsentences_server.chat.discovery.routing import _paper_discovery_routing_decision
from sixsentences_server.chat.intents import (
    _CITE_FORMAT,
    _CONTEXTUAL_SHOW_PAPER_ASK,
    _PAPER_OVERVIEW_ASK,
    _SAVE_PAPER_ASK,
    _SHOW_PAPER_ASK,
    _VERIFY_CLAIM_ASK,
    _chart_kind_for,
    _chart_scope_for,
    _claim_text_for_verification,
)
from sixsentences_server.chat.limits import RESEARCH_SEARCH_MAX, RESEARCH_SEARCH_MIN, WEB_SEARCH_MAX
from sixsentences_server.chat.public_web import (
    _OFFICIAL_WEB_VERIFICATION,
    _confirmed_public_web_query,
)
from sixsentences_server.chat.sources.reader import (
    _latest_reader_work_id,
    _requested_reader_work_id,
)
from sixsentences_server.chat.stages.state import (
    NEXT_ROUND,
    STOP_ROUNDS,
    RoundOutcome,
    ToolLoopState,
    ToolPlan,
    ToolRound,
    TurnContext,
    TurnRequest,
)
from sixsentences_server.chat.tools.decision import (
    _decide_tool,
    _extension_allowed,
    _search_call_count,
    _tool_decision_signature,
    _web_search_call_count,
)
from sixsentences_server.chat.tools.quick_research import _pending_public_web_read
from sixsentences_server.chat.tools.steps import _persist_agent_work_update
from sixsentences_server.chat.turns import _raise_if_chat_cancelled
from sixsentences_server.chat.types import _emit_chat_event
from sixsentences_server.chat.work_ids import _WORK_ID_IN, _normalize_work_id


def decide_round(
    request: TurnRequest,
    context: TurnContext,
    history: str,
    state: ToolLoopState,
    plan: ToolPlan,
    round_index: int,
) -> ToolRound | RoundOutcome:
    """Decide the round's tool: route it, apply the guarantees for explicit requests, admit it.

    Returns the admitted round, or STOP_ROUNDS or NEXT_ROUND where the rules end it early.
    """

    decision, extension_gate = _routed_decision(request, context, history, state, plan, round_index)
    decision = _with_search_coverage(request, context, history, state, decision)
    decision = _with_required_sources(request, context, state, decision)
    decision = _with_requested_chart(request, context, state, decision)
    decision = _with_requested_citation(request, context, state, decision)
    decision = _with_requested_reader(request, context, state, decision)
    decision = _with_library_save(request, context, state, decision)
    decision = _with_requested_claim_check(request, state, decision)
    decision = _with_overview_table(request, context, state, plan, round_index, decision)
    decision = _with_workspace_proposal(
        request, context, history, state, plan, round_index, decision
    )
    if (not decision or decision.get("action") != "tool") and "read_webpage" in state.tools:
        decision = _pending_public_web_read(state.steps, request.web_search_query) or decision
    if extension_gate and not _extension_allowed(decision):
        return STOP_ROUNDS
    if not decision or decision.get("action") != "tool":
        return STOP_ROUNDS
    return _admit_tool(request, history, state, decision, extension_gate, round_index)


def _routed_decision(
    request: TurnRequest,
    context: TurnContext,
    history: str,
    state: ToolLoopState,
    plan: ToolPlan,
    round_index: int,
) -> tuple[dict[str, Any] | None, bool]:
    """Start the round: check for a stop, then take the deferred decision or route.

    Returns the decision and whether the round lies beyond the base call budget.
    """

    _raise_if_chat_cancelled(request.pool)
    extension_gate = round_index >= plan.base_tool_calls
    decision = state.deferred_tool_decision
    state.deferred_tool_decision = None
    if decision is None:
        decision = (
            _paper_discovery_routing_decision(
                context.discovery_request,
                state.steps,
                context.works + state.extra_works,
                request.pool,
                state.tools,
                prior_steps=context.coverage_research_receipts,
            )
            if context.explicit_paper_discovery
            else None
        )
    if decision is None:
        decision = _decide_tool(
            request.pool,
            context.workspace_action_request or request.question,
            history,
            context.works + state.extra_works,
            state.steps,
            state.tools,
            note=context.routing_note,
            extension_gate=extension_gate,
            editable_resources=context.editable_resources,
        )
    return decision, extension_gate


def _with_search_coverage(
    request: TurnRequest,
    context: TurnContext,
    history: str,
    state: ToolLoopState,
    decision: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """Keep searching until a research request has its minimum number of searches."""

    search_steps = [step for step in state.steps if step.tool in {"find_papers", "web_search"}]
    coverage_search_steps = [
        step
        for step in [*context.coverage_research_receipts, *search_steps]
        if step.tool in {"find_papers", "web_search"}
    ]
    coverage_search_count = len(coverage_search_steps)
    minimum_search_tool = ""
    if (
        search_steps
        and coverage_search_count < RESEARCH_SEARCH_MIN
        and request.web_search_query is None
    ):
        routed_search_tool = (
            str(decision.get("tool") or "") if decision and decision.get("action") == "tool" else ""
        )
        minimum_search_tool = (
            routed_search_tool
            if routed_search_tool in {"find_papers", "web_search"}
            and routed_search_tool in state.tools
            else coverage_search_steps[-1].tool
        )
        if minimum_search_tool not in state.tools:
            minimum_search_tool = "web_search" if "web_search" in state.tools else "find_papers"
    elif not search_steps and context.explicit_web_research and "web_search" in state.tools:
        minimum_search_tool = "web_search"
    if (
        minimum_search_tool
        and decision
        and decision.get("action") == "tool"
        and decision.get("tool") == minimum_search_tool
        and decision.get("_query_ready") is True
    ):
        # The deterministic paper controller already supplied a distinct,
        # policy-shaped query. Keep its semantic reason (notably canonical
        # arXiv recovery) instead of replacing it with a generic minimum-
        # coverage query.
        minimum_search_tool = ""
    if minimum_search_tool:
        previous_queries = [step.query for step in coverage_search_steps]
        pass_number = coverage_search_count + 1
        angles = (
            "authoritative documentation and primary sources",
            "independent benchmark and evaluation evidence",
            "recent papers, technical reports and limitations",
        )
        surface: Literal["academic", "web"] = (
            "web" if minimum_search_tool == "web_search" else "academic"
        )
        search_query = (
            request.web_search_query
            if surface == "web" and request.web_search_query is not None
            else formulate_search_query(
                (
                    _paper_discovery_search_request(context.discovery_request)
                    if context.explicit_paper_discovery
                    else request.question
                ),
                request.pool,
                surface=surface,
                context=(
                    f"This is evidence-search pass {pass_number} of at least "
                    f"{RESEARCH_SEARCH_MIN}. Use the distinct angle: "
                    f"{angles[min(pass_number - 1, len(angles) - 1)]}.\n"
                    f"Current follow-up: {request.question[:1_000]}\n"
                    f"Conversation context:\n{history[-6_000:]}\n"
                    f"Current authoritative request: {request.question[:1_500]}\n"
                    f"Previous {surface} queries: {' | '.join(previous_queries[-3:])}"
                ),
            )
        )
        normalized_previous = {
            " ".join(previous.casefold().split()) for previous in previous_queries
        }
        if " ".join(search_query.casefold().split()) in normalized_previous:
            topic = previous_queries[0] if previous_queries else request.question
            search_query = f'"{topic}" {angles[min(pass_number - 1, 2)]}'[:240]
        decision = {
            "action": "tool",
            "tool": minimum_search_tool,
            "query": search_query,
            "_query_ready": True,
            "reason": f"checking a distinct {surface} evidence angle ({pass_number})",
        }
    return decision


def _with_required_sources(
    request: TurnRequest,
    context: TurnContext,
    state: ToolLoopState,
    decision: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """Send Library, narrowed-research and official-source requests to their source first."""

    if (
        "search_library" in state.tools
        and context.library_inventory_request
        and not any(step.tool == "search_library" for step in state.steps)
    ):
        decision = {
            "action": "tool",
            "tool": "search_library",
            "query": request.question,
            "reason": "the user asked about papers stored in their Library",
        }
    if (
        context.substantive_research_refinement
        and "find_papers" in state.tools
        and not any(step.tool == "find_papers" for step in state.steps)
    ):
        # A correction such as "only peer reviewed title/abstract
        # screening" changes the evidence boundary, not merely the prose.
        # Force one freshly formulated scholarly query so the answer does
        # not silently reuse a broader, now-invalid result set.
        decision = {
            "action": "tool",
            "tool": "find_papers",
            "query": context.discovery_request,
            "reason": "refreshing the evidence for the user's narrower research focus",
        }
    if (
        "web_search" in state.tools
        and _OFFICIAL_WEB_VERIFICATION.search(request.question)
        and not any(step.tool == "web_search" for step in state.steps)
        and (not decision or decision.get("tool") != "web_search")
    ):
        # An explicit request for official documentation is a source
        # constraint, not a stylistic hint. Academic retrieval may still
        # run for the research side of a compound request, but it cannot
        # substitute for the named vendor or standards source.
        decision = {
            "action": "tool",
            "tool": "web_search",
            "query": request.question,
            "reason": "the user explicitly requested an official primary source",
        }
    return decision


def _with_requested_chart(
    request: TurnRequest,
    context: TurnContext,
    state: ToolLoopState,
    decision: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """A chart wish becomes a chart even when the router shrugs; settle its kind and scope."""

    deterministic_chart_kind = _chart_kind_for(request.question)
    if decision and decision.get("tool") == "show_chart":
        if deterministic_chart_kind is None or "create_visual" in context.workspace_action_types:
            # Never let the routing model turn a generic scientific visual
            # request into an arbitrary metadata plot. Setting answer here
            # lets the guaranteed workspace-action block below prepare the
            # proper editable Visual Lab brief immediately.
            decision = {"action": "answer"}
        else:
            # The user's named dimension is authoritative even if the
            # routing model picked another supported chart.
            decision["chart"] = deterministic_chart_kind
    if (
        "show_chart" in state.tools
        and deterministic_chart_kind is not None
        and "create_visual" not in context.workspace_action_types
        and not any(step.tool == "show_chart" for step in state.steps)
        and (not decision or decision.get("tool") != "show_chart")
    ):
        decision = {
            "action": "tool",
            "tool": "show_chart",
            "chart": deterministic_chart_kind,
            "scope": _chart_scope_for(request.question),
            "reason": "the user asked for a chart",
        }
    return decision


def _with_requested_citation(
    request: TurnRequest,
    context: TurnContext,
    state: ToolLoopState,
    decision: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """A citation-format wish becomes a citation card even when the router shrugs."""

    if (
        "cite" in state.tools
        and _CITE_FORMAT.search(request.question)
        and "connect_reference_manager" not in context.workspace_action_types
        and not any(step.tool in ("cite", "export_works") for step in state.steps)
        # export_works also honours a citation-format wish ("all of them
        # as bibtex"), never override the model's better reading
        and (not decision or decision.get("tool") not in ("cite", "export_works"))
    ):
        id_match = _WORK_ID_IN.search(request.question)
        decision = {
            "action": "tool",
            "tool": "cite",
            "work_id": _normalize_work_id(id_match.group(0)) if id_match else "",
            "reason": "the user asked for a citation format",
        }
    return decision


def _with_requested_reader(
    request: TurnRequest,
    context: TurnContext,
    state: ToolLoopState,
    decision: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """A wish to see a paper opens it in the reader even when the router shrugs."""

    if (
        "show_paper" in state.tools
        and (
            _SHOW_PAPER_ASK.search(request.question)
            or _CONTEXTUAL_SHOW_PAPER_ASK.search(request.question)
        )
        and not context.explicit_table_mutation
        and not context.explicit_annotation_mutation
        and not any(step.tool == "show_paper" for step in state.steps)
        and not any(step.tool == "edit_pdf_comment" for step in state.steps)
        and (not decision or decision.get("tool") not in {"show_paper", "edit_pdf_comment"})
    ):
        reader_candidates = context.works + state.extra_works
        strict_named_reader = bool(
            context.explicit_paper_discovery
            and (
                context.discovery_constraints.foundational_only
                or context.discovery_constraints.target_author
                or context.discovery_constraints.target_year
            )
        )
        if context.explicit_paper_discovery:
            # Never open an unrelated document left in the run merely
            # because it already has a PDF. The reader candidate must
            # satisfy the current discovery topic and constraints.
            reader_candidates = paper_discovery_satisfying_works(
                context.discovery_request,
                reader_candidates,
            )
        if strict_named_reader and len(reader_candidates) == 1:
            # The author/year/type gate has already established the sole
            # exact candidate.  Do not require a second title-token match:
            # novice wording such as "Lewis 2020" may contain no word
            # from the canonical title at all.
            target_id = reader_candidates[0].id
        else:
            target_id = (
                _requested_reader_work_id(
                    request.session,
                    request.run,
                    context.discovery_request
                    if context.explicit_paper_discovery
                    else request.question,
                    reader_candidates,
                )
                if reader_candidates or not context.explicit_paper_discovery
                else ""
            )
        if (
            not target_id
            and not context.explicit_paper_discovery
            and len(context.stored_doc_work_ids) == 1
        ):
            target_id = context.stored_doc_work_ids[0]
        if (
            not target_id
            and context.explicit_paper_discovery
            and context.discovery_constraints.requested_count == 1
            and reader_candidates
        ):
            # "Show me a relevant paper" deliberately delegates the choice.
            # The candidates already passed the topic and constraint gate,
            # so the highest-ranked one is a grounded representative rather
            # than an arbitrary document left over in the run.
            target_id = reader_candidates[0].id
        if target_id:
            decision = {
                "action": "tool",
                "tool": "show_paper",
                "work_id": target_id,
                "focus": request.question,
                "reason": "the user asked to see the paper",
            }
        elif context.explicit_paper_discovery and decision and decision.get("tool") == "show_paper":
            decision = {"action": "answer"}
    return decision


def _with_library_save(
    request: TurnRequest,
    context: TurnContext,
    state: ToolLoopState,
    decision: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """A wish to keep a paper saves the one it names or the only candidate."""

    if (
        "save_paper" in state.tools
        and _SAVE_PAPER_ASK.search(request.question)
        and not context.explicit_table_mutation
        and not context.explicit_annotation_mutation
        and not any(step.tool == "save_paper" for step in state.steps)
        and (not decision or decision.get("tool") != "save_paper")
    ):
        id_match = _WORK_ID_IN.search(request.question)
        target_id = (
            _normalize_work_id(id_match.group(0))
            if id_match
            else _latest_reader_work_id(request.session, request.run.id)
        )
        if not target_id and len(context.stored_doc_work_ids) == 1:
            target_id = context.stored_doc_work_ids[0]
        if not target_id and len(context.works + state.extra_works) == 1:
            target_id = (context.works + state.extra_works)[0].id
        if target_id:
            decision = {
                "action": "tool",
                "tool": "save_paper",
                "work_id": target_id,
                "reason": "the user asked to keep the paper in the Library",
            }
    return decision


def _with_requested_claim_check(
    request: TurnRequest,
    state: ToolLoopState,
    decision: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """An explicit evidence check becomes a claim verification."""

    if (
        "verify_claim" in state.tools
        and _VERIFY_CLAIM_ASK.search(request.question)
        and not _OFFICIAL_WEB_VERIFICATION.search(request.question)
        and not any(step.tool == "verify_claim" for step in state.steps)
        and (not decision or decision.get("tool") != "verify_claim")
    ):
        decision = {
            "action": "tool",
            "tool": "verify_claim",
            "claim": _claim_text_for_verification(request.question),
            "reason": "the user asked for an explicit evidence check",
        }
    return decision


def _with_overview_table(
    request: TurnRequest,
    context: TurnContext,
    state: ToolLoopState,
    plan: ToolPlan,
    round_index: int,
    decision: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """A paper overview gets its evidence table before the base call budget ends."""

    needs_overview_table = (
        "extract_data" in state.tools
        and bool(_PAPER_OVERVIEW_ASK.search(request.question))
        and not any(step.tool == "extract_data" for step in state.steps)
        and len(context.works + state.extra_works) >= 2
    )
    if needs_overview_table and (
        not decision or decision.get("action") != "tool" or round_index >= plan.base_tool_calls - 1
    ):
        requested_table_size = min(
            20,
            max(5, context.discovery_constraints.requested_count),
        )
        decision = {
            "action": "tool",
            "tool": "extract_data",
            "columns": [
                "Year",
                "Research focus",
                "Method",
                "Sample or data",
                "Main finding",
                "Limitation",
            ],
            "work_ids": [
                work.id for work in (context.works + state.extra_works)[:requested_table_size]
            ],
            "reason": "a structured evidence map makes the requested overview easier to use",
        }
    return decision


def _with_workspace_proposal(
    request: TurnRequest,
    context: TurnContext,
    history: str,
    state: ToolLoopState,
    plan: ToolPlan,
    round_index: int,
    decision: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """Guarantee the requested workspace destination card before the base budget ends."""

    needs_workspace_proposal = (
        context.workspace_action_request is not None
        and "workspace_action" in state.tools
        and not state.workspace_proposal_attempted
        and not any(step.tool == "workspace_action" for step in state.steps)
    )
    router_is_clarifying = bool(
        decision and decision.get("action") == "tool" and decision.get("tool") == "clarify"
    )
    router_has_valid_workspace_proposal = False
    current_workspace_request = context.workspace_action_request
    if (
        decision
        and decision.get("action") == "tool"
        and decision.get("tool") == "workspace_action"
        and current_workspace_request is not None
    ):
        raw_router_proposals = decision.get("proposals")
        if not isinstance(raw_router_proposals, list):
            raw_router_proposal = decision.get("proposal")
            raw_router_proposals = (
                [raw_router_proposal] if isinstance(raw_router_proposal, dict) else []
            )
        router_has_valid_workspace_proposal = bool(
            normalize_workspace_actions_for_request(
                raw_router_proposals,
                current_workspace_request,
            )
        )
    # A durable outcome must not disappear into a prose-only answer. Let
    # the agent gather useful evidence first, then guarantee the editable
    # native card before the base budget ends. A genuine clarification is
    # preserved because its answer can authorize the card on the next turn.
    if (
        needs_workspace_proposal
        and not router_is_clarifying
        and current_workspace_request is not None
        and (
            not decision
            or decision.get("action") != "tool"
            or (
                decision.get("tool") == "workspace_action"
                and not router_has_valid_workspace_proposal
            )
            or decision.get("tool") not in state.tools
            or _tool_decision_signature(decision) in state.executed_tool_decisions
            or round_index >= plan.base_tool_calls - 1
        )
    ):
        state.workspace_proposal_attempted = True
        proposal_context = "\n".join(
            [
                *(["Recent conversation:\n" + history[-8_000:]] if history.strip() else []),
                *(f"[{work.id}] {work.title}" for work in (context.works + state.extra_works)[:10]),
                *(f"{step.tool}: {step.summary}" for step in state.steps[-6:]),
            ]
        )
        fallback_proposals = propose_workspace_actions(
            request.pool,
            current_workspace_request,
            context=proposal_context,
        )
        if fallback_proposals:
            decision = {
                "action": "tool",
                "tool": "workspace_action",
                "proposals": fallback_proposals,
                "reason": "the requested outcome is ready as an editable native workspace",
            }
    return decision


def _admit_tool(
    request: TurnRequest,
    history: str,
    state: ToolLoopState,
    decision: dict[str, Any],
    extension_gate: bool,
    round_index: int,
) -> ToolRound | RoundOutcome:
    """Admit the decided tool within the menu, the search budgets and the calls made.

    Formulates search queries, records an extension checkpoint and returns the round;
    a tool outside the menu or a repeated call stops the rounds, a spent search
    budget goes on with the next round.
    """

    tool = str(decision.get("tool", ""))
    if tool not in state.tools:
        return STOP_ROUNDS
    if (
        tool in {"web_search", "find_papers"}
        and _search_call_count(state.steps) >= RESEARCH_SEARCH_MAX
    ):
        # Preserve room for reading and presenting the strongest sources,
        # but never let a routing model exceed the explicit search budget.
        state.tools.pop("web_search", None)
        state.tools.pop("find_papers", None)
        return NEXT_ROUND
    if tool == "web_search" and _web_search_call_count(state.steps) >= WEB_SEARCH_MAX:
        # Live Sonar calls carry a provider-side fee. Keep the separate
        # six-call ceiling even when more scholarly refinements remain.
        state.tools.pop("web_search", None)
        return NEXT_ROUND
    if tool in {"web_search", "find_papers"}:
        proposed_query = str(decision.get("query") or "").strip()
        query_ready = bool(decision.pop("_query_ready", False))
        if tool == "web_search":
            # Never send a router draft that may encode prior transcript,
            # manuscript, upload or selected-passage context to Sonar.
            decision["query"] = _confirmed_public_web_query(
                request.question, request.pool, state.steps, approved_query=request.web_search_query
            )
        elif not query_ready and query_requires_formulation(proposed_query, request.question):
            decision["query"] = formulate_search_query(
                request.question,
                request.pool,
                surface="academic",
                context=(
                    f"Current user request:\n{request.question[:2_000]}\n\n"
                    f"Router draft (use only if it adds a real entity):\n"
                    f"{proposed_query[:500]}\n\n"
                    f"Recent conversation:\n{history[-2_000:]}"
                ),
            )
    signature = _tool_decision_signature(decision)
    if signature in state.executed_tool_decisions:
        # The observation is already in the prompt. Repeating the same
        # call spends quota, clutters the timeline and cannot add evidence.
        return STOP_ROUNDS
    state.executed_tool_decisions.add(signature)
    if extension_gate:
        reason_label = (
            "the current evidence is still incomplete"
            if decision.get("extension_reason") == "insufficient_evidence"
            else "a finding opened a materially different direction"
        )
        next_tool = str(decision.get("tool") or "the next evidence step").replace("_", " ")
        _persist_agent_work_update(
            request.session,
            request.run,
            stage="checkpoint",
            label="Extended the evidence check",
            items=[
                f"Continue with {next_tool}",
                "Reassess coverage after this result",
            ],
            reason=reason_label,
            iteration=round_index + 1,
            event_sink=request.event_sink,
        )
        _emit_chat_event(
            request.event_sink,
            "activity",
            {
                "phase": "planning",
                "label": f"Extending the research because {reason_label}",
            },
        )
    reason = str(decision.get("reason", ""))
    _raise_if_chat_cancelled(request.pool)
    return ToolRound(round_index=round_index, decision=decision, tool=tool, reason=reason)
