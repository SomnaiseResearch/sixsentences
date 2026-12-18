"""Grounded question-answering over a run's retrieved works.

This is the product's "evidence layer": a user asks a question about the
results and the model answers using ONLY the run's corpus works, citing them by
their canonical id. It is the same anti-hallucination stance as the rest of the
system (VISION.md #1/#6): the model is a reader over a closed source set, never
a knowledge source. The prompt forces citation-by-id and permits abstention;
the response is post-filtered so reported citations are real work ids that were
actually in the context.
"""

from collections.abc import Callable
from typing import Any, Literal

from sqlalchemy.orm import Session

from sixsentences_server.acquisition.service import Acquirer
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
from sixsentences_server.chat.limits import (
    RESEARCH_SEARCH_MAX,
    RESEARCH_SEARCH_MIN,
    WEB_SEARCH_MAX,
)
from sixsentences_server.chat.public_web import (
    _OFFICIAL_WEB_VERIFICATION,
    _confirmed_public_web_query,
)
from sixsentences_server.chat.sources.reader import (
    _latest_reader_work_id,
    _requested_reader_work_id,
)
from sixsentences_server.chat.sources.works import (
    _arxiv_discovery_from_tool_step,
    _arxiv_works_from_web_step,
    _attach_discovered_works,
    _hydrate_open_access_from_discovery,
)
from sixsentences_server.chat.stages.context import gather_context
from sixsentences_server.chat.stages.finish import finish_turn
from sixsentences_server.chat.stages.handlers.dispatch import ROUND_HANDLERS
from sixsentences_server.chat.stages.opening import open_turn, read_shared_urls
from sixsentences_server.chat.stages.planning import (
    count_tool_rounds,
    plan_tools,
    research_before_rounds,
)
from sixsentences_server.chat.stages.request import validate_request
from sixsentences_server.chat.stages.state import ToolLoopState, ToolRound
from sixsentences_server.chat.tools.catalog import (
    _enable_work_tools,
)
from sixsentences_server.chat.tools.decision import (
    _decide_tool,
    _extension_allowed,
    _search_call_count,
    _tool_decision_signature,
    _web_search_call_count,
)
from sixsentences_server.chat.tools.execution import (
    _execute_tool_live,
    _pool_web_search_runtime,
)
from sixsentences_server.chat.tools.papers import (
    _save_paper_step,
    _show_paper_step,
)
from sixsentences_server.chat.tools.quick_research import _pending_public_web_read
from sixsentences_server.chat.tools.steps import (
    _allowed_read_webpage_urls,
    _finish_tool_step_live,
    _persist_agent_work_update,
    _start_tool_step_live,
)
from sixsentences_server.chat.turns import (
    _raise_if_chat_cancelled,
)
from sixsentences_server.chat.types import (
    ChatAnswer,
    ChatEventSink,
    _emit_chat_event,
)
from sixsentences_server.chat.work_ids import (
    _WORK_ID_IN,
    _normalize_work_id,
)
from sixsentences_server.connectors.websearch import (
    WebSearchCallBudget,
    web_search_failure_is_terminal,
)
from sixsentences_server.core.db import Run
from sixsentences_server.llm.pool import LLMPool


def answer_question(
    session: Session,
    run: Run,
    pool: LLMPool,
    question: str,
    *,
    context_size: int | None = None,  # None = adaptive (the default)
    verify: bool = True,
    allow_tools: bool = True,
    acquirer: Acquirer | None = None,  # injected in tests; default = live OA service
    selection: dict[str, Any] | None = None,  # a passage marked in the reader
    response_language: str = "en",
    assistant_preferences: dict[str, Any] | None = None,
    event_sink: ChatEventSink | None = None,
    delta_sink: Callable[[str], None] | None = None,
    reasoning_sink: Callable[[str], None] | None = None,
    stream_reset_sink: Callable[[], None] | None = None,
    viewer_user_id: int | None = None,
    web_search_public_data_confirmed: bool = False,
    web_search_query: str | None = None,
    web_search_notice_version: str | None = None,
) -> ChatAnswer:
    request = validate_request(
        session,
        run,
        pool,
        question,
        context_size=context_size,
        verify=verify,
        allow_tools=allow_tools,
        acquirer=acquirer,
        selection=selection,
        response_language=response_language,
        assistant_preferences=assistant_preferences,
        event_sink=event_sink,
        delta_sink=delta_sink,
        reasoning_sink=reasoning_sink,
        stream_reset_sink=stream_reset_sink,
        viewer_user_id=viewer_user_id,
        web_search_public_data_confirmed=web_search_public_data_confirmed,
        web_search_query=web_search_query,
        web_search_notice_version=web_search_notice_version,
    )
    context, tools = gather_context(request)

    history = open_turn(request, context)

    # agentic loop: the model may route through tools before answering; every
    # step is persisted as a role="tool" message so the UI can show the work.
    # "What can you do" is about the product, never the literature: it skips
    # the tools entirely and answers from the self-knowledge section.
    state = ToolLoopState(
        steps=[],
        web_search_budget=WebSearchCallBudget(limit=WEB_SEARCH_MAX),
        extra_works=[],
        tools=tools,
    )
    direct_urls = read_shared_urls(request, context, state)
    plan = plan_tools(request, context, state)
    consumed_research_tools = research_before_rounds(
        request, context, history, state, direct_urls, plan
    )
    tool_rounds = count_tool_rounds(request, state, plan, consumed_research_tools)
    for round_index in range(len(state.steps), tool_rounds):
        _raise_if_chat_cancelled(pool)
        extension_gate = round_index >= plan.base_tool_calls
        decision = state.deferred_tool_decision
        state.deferred_tool_decision = None
        if decision is None:
            decision = (
                _paper_discovery_routing_decision(
                    context.discovery_request,
                    state.steps,
                    context.works + state.extra_works,
                    pool,
                    state.tools,
                    prior_steps=context.coverage_research_receipts,
                )
                if context.explicit_paper_discovery
                else None
            )
        if decision is None:
            decision = _decide_tool(
                pool,
                context.workspace_action_request or question,
                history,
                context.works + state.extra_works,
                state.steps,
                state.tools,
                note=context.routing_note,
                extension_gate=extension_gate,
                editable_resources=context.editable_resources,
            )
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
                str(decision.get("tool") or "")
                if decision and decision.get("action") == "tool"
                else ""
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
                        else question
                    ),
                    pool,
                    surface=surface,
                    context=(
                        f"This is evidence-search pass {pass_number} of at least "
                        f"{RESEARCH_SEARCH_MIN}. Use the distinct angle: "
                        f"{angles[min(pass_number - 1, len(angles) - 1)]}.\n"
                        f"Current follow-up: {question[:1_000]}\n"
                        f"Conversation context:\n{history[-6_000:]}\n"
                        f"Current authoritative request: {question[:1_500]}\n"
                        f"Previous {surface} queries: {' | '.join(previous_queries[-3:])}"
                    ),
                )
            )
            normalized_previous = {
                " ".join(previous.casefold().split()) for previous in previous_queries
            }
            if " ".join(search_query.casefold().split()) in normalized_previous:
                topic = previous_queries[0] if previous_queries else question
                search_query = f'"{topic}" {angles[min(pass_number - 1, 2)]}'[:240]
            decision = {
                "action": "tool",
                "tool": minimum_search_tool,
                "query": search_query,
                "_query_ready": True,
                "reason": f"checking a distinct {surface} evidence angle ({pass_number})",
            }
        if (
            "search_library" in state.tools
            and context.library_inventory_request
            and not any(step.tool == "search_library" for step in state.steps)
        ):
            decision = {
                "action": "tool",
                "tool": "search_library",
                "query": question,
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
            and _OFFICIAL_WEB_VERIFICATION.search(question)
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
                "query": question,
                "reason": "the user explicitly requested an official primary source",
            }
        # explicit requests are guaranteed: a chart wish becomes a chart even
        # when the routing model shrugs, ditto for citations and the reader
        deterministic_chart_kind = _chart_kind_for(question)
        if decision and decision.get("tool") == "show_chart":
            if (
                deterministic_chart_kind is None
                or "create_visual" in context.workspace_action_types
            ):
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
                "scope": _chart_scope_for(question),
                "reason": "the user asked for a chart",
            }
        if (
            "cite" in state.tools
            and _CITE_FORMAT.search(question)
            and "connect_reference_manager" not in context.workspace_action_types
            and not any(step.tool in ("cite", "export_works") for step in state.steps)
            # export_works also honours a citation-format wish ("all of them
            # as bibtex") — never override the model's better reading
            and (not decision or decision.get("tool") not in ("cite", "export_works"))
        ):
            id_match = _WORK_ID_IN.search(question)
            decision = {
                "action": "tool",
                "tool": "cite",
                "work_id": _normalize_work_id(id_match.group(0)) if id_match else "",
                "reason": "the user asked for a citation format",
            }
        if (
            "show_paper" in state.tools
            and (_SHOW_PAPER_ASK.search(question) or _CONTEXTUAL_SHOW_PAPER_ASK.search(question))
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
                        session,
                        run,
                        context.discovery_request if context.explicit_paper_discovery else question,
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
                    "focus": question,
                    "reason": "the user asked to see the paper",
                }
            elif (
                context.explicit_paper_discovery
                and decision
                and decision.get("tool") == "show_paper"
            ):
                decision = {"action": "answer"}
        if (
            "save_paper" in state.tools
            and _SAVE_PAPER_ASK.search(question)
            and not context.explicit_table_mutation
            and not context.explicit_annotation_mutation
            and not any(step.tool == "save_paper" for step in state.steps)
            and (not decision or decision.get("tool") != "save_paper")
        ):
            id_match = _WORK_ID_IN.search(question)
            target_id = (
                _normalize_work_id(id_match.group(0))
                if id_match
                else _latest_reader_work_id(session, run.id)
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
        if (
            "verify_claim" in state.tools
            and _VERIFY_CLAIM_ASK.search(question)
            and not _OFFICIAL_WEB_VERIFICATION.search(question)
            and not any(step.tool == "verify_claim" for step in state.steps)
            and (not decision or decision.get("tool") != "verify_claim")
        ):
            decision = {
                "action": "tool",
                "tool": "verify_claim",
                "claim": _claim_text_for_verification(question),
                "reason": "the user asked for an explicit evidence check",
            }
        needs_overview_table = (
            "extract_data" in state.tools
            and bool(_PAPER_OVERVIEW_ASK.search(question))
            and not any(step.tool == "extract_data" for step in state.steps)
            and len(context.works + state.extra_works) >= 2
        )
        if needs_overview_table and (
            not decision
            or decision.get("action") != "tool"
            or round_index >= plan.base_tool_calls - 1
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
                    *(
                        f"[{work.id}] {work.title}"
                        for work in (context.works + state.extra_works)[:10]
                    ),
                    *(f"{step.tool}: {step.summary}" for step in state.steps[-6:]),
                ]
            )
            fallback_proposals = propose_workspace_actions(
                pool,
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
        if (not decision or decision.get("action") != "tool") and "read_webpage" in state.tools:
            decision = _pending_public_web_read(state.steps, request.web_search_query) or decision
        if extension_gate and not _extension_allowed(decision):
            break
        if not decision or decision.get("action") != "tool":
            break
        tool = str(decision.get("tool", ""))
        if tool not in state.tools:
            break
        if (
            tool in {"web_search", "find_papers"}
            and _search_call_count(state.steps) >= RESEARCH_SEARCH_MAX
        ):
            # Preserve room for reading and presenting the strongest sources,
            # but never let a routing model exceed the explicit search budget.
            state.tools.pop("web_search", None)
            state.tools.pop("find_papers", None)
            continue
        if tool == "web_search" and _web_search_call_count(state.steps) >= WEB_SEARCH_MAX:
            # Live Sonar calls carry a provider-side fee. Keep the separate
            # six-call ceiling even when more scholarly refinements remain.
            state.tools.pop("web_search", None)
            continue
        if tool in {"web_search", "find_papers"}:
            proposed_query = str(decision.get("query") or "").strip()
            query_ready = bool(decision.pop("_query_ready", False))
            if tool == "web_search":
                # Never send a router draft that may encode prior transcript,
                # manuscript, upload or selected-passage context to Sonar.
                decision["query"] = _confirmed_public_web_query(
                    question, pool, state.steps, approved_query=request.web_search_query
                )
            elif not query_ready and query_requires_formulation(proposed_query, question):
                decision["query"] = formulate_search_query(
                    question,
                    pool,
                    surface="academic",
                    context=(
                        f"Current user request:\n{question[:2_000]}\n\n"
                        f"Router draft (use only if it adds a real entity):\n"
                        f"{proposed_query[:500]}\n\n"
                        f"Recent conversation:\n{history[-2_000:]}"
                    ),
                )
        signature = _tool_decision_signature(decision)
        if signature in state.executed_tool_decisions:
            # The observation is already in the prompt. Repeating the same
            # call spends quota, clutters the timeline and cannot add evidence.
            break
        state.executed_tool_decisions.add(signature)
        if extension_gate:
            reason_label = (
                "the current evidence is still incomplete"
                if decision.get("extension_reason") == "insufficient_evidence"
                else "a finding opened a materially different direction"
            )
            next_tool = str(decision.get("tool") or "the next evidence step").replace("_", " ")
            _persist_agent_work_update(
                session,
                run,
                stage="checkpoint",
                label="Extended the evidence check",
                items=[
                    f"Continue with {next_tool}",
                    "Reassess coverage after this result",
                ],
                reason=reason_label,
                iteration=round_index + 1,
                event_sink=event_sink,
            )
            _emit_chat_event(
                event_sink,
                "activity",
                {
                    "phase": "planning",
                    "label": f"Extending the research because {reason_label}",
                },
            )
        reason = str(decision.get("reason", ""))
        _raise_if_chat_cancelled(pool)

        tool_round = ToolRound(round_index=round_index, decision=decision, tool=tool, reason=reason)
        handler = ROUND_HANDLERS.get(tool)
        if handler is not None:
            outcome = handler(request, context, state, tool_round)
            if outcome.answer is not None:
                return outcome.answer
            if outcome.next == "break":
                break
            continue

        # tools with richer arguments flatten into the dispatcher's one query
        if tool == "read_webpage":
            decision["query"] = str(decision.get("url") or decision.get("query") or "").strip()
        elif tool == "citation_graph":
            # self-explanatory decision names map onto the index's filter
            # semantics ("cited_by" reads like the citing side but is not)
            raw_direction = str(decision.get("direction", "citing")).strip()
            direction = {
                "citing": "cites",
                "cites": "cites",
                "references": "cited_by",
                "cited_by": "cited_by",
            }.get(raw_direction, "cites")
            graph_id = str(decision.get("work_id", "")).strip()
            decision["query"] = f"{direction}:{graph_id}" if graph_id else ""
        query = str(decision.get("query", "")).strip()
        if not query:
            break

        def _same_query(a: str, b: str) -> bool:
            # case/whitespace variants of the same call yield the same data
            return " ".join(a.lower().split()) == " ".join(b.lower().split())

        if any(s.tool == tool and _same_query(s.query, query) for s in state.steps):
            break  # an identical repeat gains nothing: answer instead

        with _pool_web_search_runtime(pool, state.web_search_budget):
            step, found = _execute_tool_live(
                session,
                run,
                tool,
                query,
                reason,
                round_index + 1,
                event_sink,
                allowed_read_urls=_allowed_read_webpage_urls(
                    [*context.coverage_research_receipts, *state.steps],
                    trusted_urls=direct_urls,
                ),
            )
        if tool == "web_search":
            arxiv_hits = _arxiv_works_from_web_step(context.discovery_request or question, step)
            known_found = {work.id for work in found}
            found.extend(work for work in arxiv_hits if work.id not in known_found)
        _raise_if_chat_cancelled(pool)
        state.steps.append(step)
        if tool == "web_search" and request.web_search_query is not None:
            state.tools.pop("web_search", None)
        if tool == "web_search" and step.status == "failed" and step.results:
            error_code = str(step.results[0].get("error_code") or "")
            if web_search_failure_is_terminal(error_code):
                state.tools.pop("web_search", None)
        known = {w.id for w in context.works} | {w.id for w in state.extra_works}
        state.extra_works.extend(w for w in found if w.id not in known)
        _attach_discovered_works(
            session,
            run,
            found,
            source=f"{tool}-chat",
        )
        if found:
            _enable_work_tools(state.tools)
        recovery_discoveries = list(found)
        failed_paper_steps = [
            candidate
            for candidate in state.steps[:-1]
            if candidate.tool in {"show_paper", "save_paper"}
            and candidate.results
            and candidate.results[0].get("error")
        ]
        for failed_step in failed_paper_steps:
            if direct_arxiv := _arxiv_discovery_from_tool_step(
                session,
                failed_step.query,
                step,
            ):
                recovery_discoveries.append(direct_arxiv)
        if recovery_discoveries:
            # A later web/arXiv discovery can repair stale corpus metadata
            # after an explicit save/open action failed earlier in this turn.
            # Retry the user's requested outcome immediately instead of ending
            # with the contradictory "found it, but cannot download it" state.
            for failed_step in failed_paper_steps:
                action_key = (failed_step.tool, failed_step.query)
                if action_key in state.recovered_paper_actions:
                    continue
                if not _hydrate_open_access_from_discovery(
                    session,
                    failed_step.query,
                    recovery_discoveries,
                ):
                    continue
                state.recovered_paper_actions.add(action_key)
                recovery_reason = (
                    "the later scholarly web result supplied a verified open-access copy"
                )
                retry_row = _start_tool_step_live(
                    session,
                    run,
                    failed_step.tool,
                    failed_step.query,
                    recovery_reason,
                    round_index + 1,
                    event_sink,
                )
                if failed_step.tool == "show_paper":
                    recovered_step, recovered_payload = _show_paper_step(
                        session,
                        run,
                        pool,
                        failed_step.query,
                        question,
                        recovery_reason,
                        acquirer=acquirer,
                    )
                else:
                    recovered_step, recovered_payload = _save_paper_step(
                        session,
                        run,
                        failed_step.query,
                        recovery_reason,
                        acquirer=acquirer,
                    )
                state.steps.append(recovered_step)
                _finish_tool_step_live(
                    session,
                    retry_row,
                    recovered_step,
                    iteration=round_index + 1,
                    extra_payload=recovered_payload or {},
                    event_sink=event_sink,
                )
        if not step.results:
            if step.tool == "find_papers" and _search_call_count(state.steps) < RESEARCH_SEARCH_MIN:
                continue
            if step.tool == "web_search" and _search_call_count(state.steps) < RESEARCH_SEARCH_MIN:
                continue
            break  # a dry non-recoverable tool call: answer with what we have

    return finish_turn(
        request, context, history, plan.evidence_request, state.steps, state.extra_works
    )
