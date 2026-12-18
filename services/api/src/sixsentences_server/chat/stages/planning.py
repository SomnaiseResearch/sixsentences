"""Tool planning of a chat turn: call limits, research ahead of the rounds, round count."""

from sixsentences_server.chat.discovery.routing import _paper_discovery_routing_decision
from sixsentences_server.chat.information_request import information_request
from sixsentences_server.chat.intents import (
    _BROAD_WEB_RESEARCH,
    _CAPABILITY_ASK,
    _CITE_FORMAT,
    _CLARIFY_ASK,
    _CONTEXTUAL_SHOW_PAPER_ASK,
    _NO_NEW_RESEARCH,
    _PAPER_OVERVIEW_ASK,
    _SAVE_PAPER_ASK,
    _SHOW_PAPER_ASK,
    _VERIFY_CLAIM_ASK,
    _chart_kind_for,
)
from sixsentences_server.chat.limits import RESEARCH_SEARCH_MIN
from sixsentences_server.chat.public_web import _OFFICIAL_WEB_VERIFICATION
from sixsentences_server.chat.stages.state import ToolLoopState, ToolPlan, TurnContext, TurnRequest
from sixsentences_server.chat.tools.decision import _research_tool_call_limits
from sixsentences_server.chat.tools.execution import _run_quick_answer_research_agent
from sixsentences_server.chat.tools.steps import _research_plan_items
from sixsentences_server.chat.types import _emit_chat_event


def plan_tools(request: TurnRequest, context: TurnContext, state: ToolLoopState) -> ToolPlan:
    """Settle the turn's tool call limits and whether it asks for special tools or evidence."""

    base_tool_calls, hard_tool_limit = _research_tool_call_limits(
        request.question,
        explicit_paper_discovery=context.explicit_paper_discovery,
        explicit_web_research=context.explicit_web_research,
        # Any turn that can reach an external search receives the full
        # adaptive ceiling. This does not force every available call: the router may
        # stop once coverage is sufficient, but a simple first formulation is
        # no longer artificially capped at the ordinary chat budget.
        substantive_research_refinement=(
            context.substantive_research_refinement
            or bool({"find_papers", "web_search"}.intersection(state.tools))
        ),
    )
    # Productive first slice of the shared AgentRunner migration. Read-only
    # evidence gathering now follows one observable Decide -> Act -> Observe
    # loop. The legacy policy loop below intentionally retains reader cards,
    # mutations, exports and confirmation-required workspace actions until
    # their richer argument contracts move into the shared registry.
    special_tool_request = bool(
        request.selection
        or context.library_inventory_request
        or context.workspace_action_request is not None
        or context.explicit_table_mutation
        or context.new_evidence_table_requested
        or context.explicit_annotation_mutation
        or _NO_NEW_RESEARCH.search(request.question)
        or _CLARIFY_ASK.search(request.question)
        or _CITE_FORMAT.search(request.question)
        or _SHOW_PAPER_ASK.search(request.question)
        or _CONTEXTUAL_SHOW_PAPER_ASK.search(request.question)
        or _SAVE_PAPER_ASK.search(request.question)
        or _VERIFY_CLAIM_ASK.search(request.question)
        or _PAPER_OVERVIEW_ASK.search(request.question)
        or _chart_kind_for(request.question) is not None
    )
    evidence_request = bool(
        information_request(request.question)
        or context.explicit_web_research
        or context.explicit_paper_discovery
    )
    return ToolPlan(
        base_tool_calls=base_tool_calls,
        hard_tool_limit=hard_tool_limit,
        special_tool_request=special_tool_request,
        evidence_request=evidence_request,
    )


def research_before_rounds(
    request: TurnRequest,
    context: TurnContext,
    history: str,
    state: ToolLoopState,
    direct_urls: list[str],
    plan: ToolPlan,
) -> set[str]:
    """Run the research agent ahead of the tool rounds unless the request needs other tools.

    Returns the research tools it used up; a decision it defers to the first round is kept
    in the state.
    """

    consumed_research_tools: set[str] = set()
    if (
        state.tools
        and not plan.special_tool_request
        and not _CAPABILITY_ASK.search(request.question)
    ):
        focused_official_source_check = bool(
            _OFFICIAL_WEB_VERIFICATION.search(request.question)
            and not context.explicit_paper_discovery
            and not context.substantive_research_refinement
            and not _BROAD_WEB_RESEARCH.search(request.question)
        )
        minimum_searches = (
            1
            if focused_official_source_check or request.web_search_query is not None
            else RESEARCH_SEARCH_MIN
            if (
                context.explicit_web_research
                or context.explicit_paper_discovery
                or context.substantive_research_refinement
                or _OFFICIAL_WEB_VERIFICATION.search(request.question)
            )
            else 0
        )
        consumed_research_tools, state.deferred_tool_decision = _run_quick_answer_research_agent(
            request.session,
            request.run,
            request.pool,
            request=request.question,
            history=history,
            works=context.works,
            discovered_works=state.extra_works,
            steps=state.steps,
            tools=state.tools,
            base_tool_calls=plan.base_tool_calls,
            hard_tool_limit=plan.hard_tool_limit,
            minimum_searches=minimum_searches,
            expand_search_floor_after_first=(
                not focused_official_source_check and request.web_search_query is None
            ),
            prior_steps=context.coverage_research_receipts,
            preferred_search_tool=(
                "web_search"
                if context.explicit_web_research
                or _OFFICIAL_WEB_VERIFICATION.search(request.question)
                else "find_papers"
                if context.explicit_paper_discovery
                else ""
            ),
            note=context.routing_note,
            source="agent-research-chat",
            event_sink=request.event_sink,
            plan_steps=_research_plan_items(
                has_direct_urls=bool(direct_urls),
                library_inventory_request=context.library_inventory_request,
                explicit_paper_discovery=context.explicit_paper_discovery,
                has_selection=bool(request.selection),
                workspace_action_request=context.workspace_action_request,
            ),
            decision_controller=(
                lambda: (
                    _paper_discovery_routing_decision(
                        context.discovery_request,
                        state.steps,
                        [*context.works, *state.extra_works],
                        request.pool,
                        state.tools,
                        prior_steps=context.coverage_research_receipts,
                    )
                    if context.agentic_paper_discovery
                    else None
                )
            ),
            web_search_budget=state.web_search_budget,
            trusted_read_urls=direct_urls,
            approved_web_query=request.web_search_query,
            require_evidence=plan.evidence_request,
        )
        if not (context.agentic_paper_discovery and state.deferred_tool_decision is not None):
            for consumed_tool in consumed_research_tools:
                state.tools.pop(consumed_tool, None)
    return consumed_research_tools


def count_tool_rounds(
    request: TurnRequest, state: ToolLoopState, plan: ToolPlan, consumed_research_tools: set[str]
) -> int:
    """The number of tool rounds left after the research agent; announce planning if any."""

    tool_rounds = (
        0
        if _CAPABILITY_ASK.search(request.question)
        or (consumed_research_tools and state.deferred_tool_decision is None)
        else (plan.hard_tool_limit if state.tools else 0)
    )
    if tool_rounds:
        _emit_chat_event(
            request.event_sink,
            "activity",
            {
                "phase": "planning",
                "label": "Choosing the next evidence step from the material already available",
            },
        )
    return tool_rounds
