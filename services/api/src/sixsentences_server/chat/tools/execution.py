"""Tool execution for a chat turn and the quick-answer research agent run."""

from collections.abc import Callable, Collection, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

import httpx
from sqlalchemy.orm import Session

from sixsentences_server.agent.events import agent_event_sink
from sixsentences_server.agent.loop import (
    AgentFinalValidation,
    AgentLimits,
    AgentRunner,
    AgentTool,
    AgentToolResult,
)
from sixsentences_server.agent.research_plan import MIN_RESEARCH_ANGLES, build_research_plan
from sixsentences_server.agent.search_query import (
    formulate_search_query,
    query_requires_formulation,
)
from sixsentences_server.chat.limits import (
    ACADEMIC_TOOL_RESULTS,
    FORCED_SEARCH_ATTEMPTS,
    FORCED_SEARCH_TIMEOUT_SECONDS,
    RESEARCH_SEARCH_MAX,
    TOOL_RESULTS,
    WEB_SEARCH_MAX,
)
from sixsentences_server.chat.public_web import _confirmed_public_web_query
from sixsentences_server.chat.sources.web_pages import _read_webpage_results, _web_citation_key
from sixsentences_server.chat.sources.works import _attach_discovered_works, _work_from_shared_url
from sixsentences_server.chat.tools.catalog import _enable_work_tools
from sixsentences_server.chat.tools.quick_research import (
    _AGENT_RESEARCH_TOOLS,
    _agent_research_schema,
    _QuickAnswerResearchDecisionPool,
    _runner_tool_query,
)
from sixsentences_server.chat.tools.steps import (
    _allowed_read_webpage_urls,
    _finish_tool_step_live,
    _publish_quick_answer_agent_event,
    _start_tool_step_live,
)
from sixsentences_server.chat.turns import _raise_if_chat_cancelled
from sixsentences_server.chat.types import ChatEventSink, ToolStep
from sixsentences_server.chat.work_ids import _OPENALEX_WORK_ID
from sixsentences_server.config import Settings, get_settings
from sixsentences_server.connectors.openalex import (
    OpenAlexClient,
    OpenAlexError,
    sanitize_search_text,
)
from sixsentences_server.connectors.webharvest import harvest_works
from sixsentences_server.connectors.websearch import (
    WebSearchCallBudget,
    WebSearchClient,
    WebSearchService,
    web_search_failure_is_retryable,
    web_search_failure_is_terminal,
    web_search_runtime,
)
from sixsentences_server.core.db import Run
from sixsentences_server.core.models import WorkRecord
from sixsentences_server.llm.base import BudgetExceededError, LLMCancelledError, LLMUsage
from sixsentences_server.llm.pool import LLMPool


def _work_results(found: list[WorkRecord]) -> list[dict[str, Any]]:
    return [
        {
            "id": work.id,
            "title": work.title,
            "year": work.year,
            "venue": work.venue,
            "cited_by_count": work.cited_by_count,
        }
        for work in found
    ]


@contextmanager
def _pool_web_search_runtime(
    pool: LLMPool,
    call_budget: WebSearchCallBudget,
) -> Any:
    """Charge a direct Sonar call through the pool's shared budget and sink."""

    def _record(usage: LLMUsage) -> None:
        pool.usage.append(usage)
        if pool.on_usage is not None:
            pool.on_usage(usage)

    with web_search_runtime(
        budget=pool.budget,
        on_usage=_record,
        call_budget=call_budget,
    ):
        yield


_BOUNDED_SCHOLARLY_SEARCH: ContextVar[bool] = ContextVar(
    "sixsentences_bounded_scholarly_search", default=False
)


def _scholarly_client(settings: Settings) -> OpenAlexClient:
    """Return the OpenAlex client for one tool call.

    A search the runtime forces to ground an answer uses a short timeout and
    two attempts, so an unresponsive index delays the answer by seconds, not
    minutes. Searches the planner chooses keep the patient defaults.
    """

    if _BOUNDED_SCHOLARLY_SEARCH.get():
        return OpenAlexClient(
            mailto=settings.openalex_mailto,
            api_key=settings.openalex_api_key,
            timeout=FORCED_SEARCH_TIMEOUT_SECONDS,
            max_attempts=FORCED_SEARCH_ATTEMPTS,
        )
    return OpenAlexClient(mailto=settings.openalex_mailto, api_key=settings.openalex_api_key)


def _execute_tool(tool: str, query: str, reason: str) -> tuple[ToolStep, list[WorkRecord]]:
    """Run one tool call; returns the step record and any works found live."""
    settings = get_settings()
    step = ToolStep(tool=tool, query=query, reason=reason)
    extra: list[WorkRecord] = []
    if tool == "read_webpage":
        step.results = _read_webpage_results(query)
        if resolved := _work_from_shared_url(query):
            extra = [resolved]
    elif tool == "citation_graph":
        direction, _, work_id = query.partition(":")
        if _OPENALEX_WORK_ID.fullmatch(work_id) is None:
            step.status = "failed"
            step.results = [
                {
                    "error": "citation graph lookup requires an OpenAlex work identity",
                    "error_code": "unsupported_provider_identity",
                    "retryable": False,
                }
            ]
        else:
            oa = OpenAlexClient(
                mailto=settings.openalex_mailto,
                api_key=settings.openalex_api_key,
            )
            try:
                extra = oa.related(work_id, direction=direction, limit=TOOL_RESULTS)
            except (OpenAlexError, httpx.HTTPError):
                extra = []
                step.status = "failed"
                step.results = [
                    {
                        "error": "the scholarly connector was temporarily unavailable",
                        "error_code": "connector_failed",
                        "retryable": True,
                    }
                ]
        if step.status != "failed":
            step.results = _work_results(extra)
    elif tool == "author_lookup":
        oa = OpenAlexClient(mailto=settings.openalex_mailto, api_key=settings.openalex_api_key)
        try:
            extra = oa.author_works(query, limit=TOOL_RESULTS)
        except (OpenAlexError, httpx.HTTPError):
            extra = []
            step.status = "failed"
            step.results = [
                {
                    "error": "the scholarly connector was temporarily unavailable",
                    "error_code": "connector_failed",
                    "retryable": True,
                }
            ]
        if step.status != "failed":
            step.results = _work_results(extra)
    elif tool == "web_search" and settings.websearch_enabled:
        client = WebSearchClient(
            settings.websearch_openrouter_api_key,
            url=settings.openrouter_endpoint("chat/completions"),
        )
        search_service = WebSearchService(client)
        discovered = search_service.discover([query], limit=TOOL_RESULTS)
        if search_service.failure_codes:
            error_code = search_service.failure_codes[-1]
            retryable = web_search_failure_is_retryable(error_code)
            step.status = "failed"
            step.results = [
                {
                    "error": (
                        "the web-search connector was temporarily unavailable"
                        if retryable
                        else "the web-search request could not be sent safely"
                    ),
                    "error_code": error_code,
                    "retryable": retryable,
                }
            ]
            return step, []
        for src in discovered:
            step.results.append(
                {
                    "title": src.title,
                    "url": src.url,
                    "domain": src.domain,
                    "snippet": src.snippet[:280],
                    "category": src.category,
                    "quality": src.quality,
                }
            )
        if discovered:
            oa = OpenAlexClient(
                mailto=settings.openalex_mailto,
                api_key=settings.openalex_api_key,
            )
            try:
                extra = harvest_works(
                    discovered,
                    oa,
                    limit=TOOL_RESULTS,
                ).works
            except (OpenAlexError, httpx.HTTPError):
                extra = []
    elif tool == "find_papers":
        oa = _scholarly_client(settings)
        try:
            extra = oa.search(sanitize_search_text(query), limit=ACADEMIC_TOOL_RESULTS)
        except (OpenAlexError, httpx.HTTPError):
            extra = []
            step.status = "failed"
            step.results = [
                {
                    "error": "the scholarly connector was temporarily unavailable",
                    "error_code": "connector_failed",
                    "retryable": True,
                }
            ]
        for work in extra:
            step.results.append(
                {
                    "id": work.id,
                    "title": work.title,
                    "year": work.year,
                    "venue": work.venue,
                    "cited_by_count": work.cited_by_count,
                }
            )
    if tool in {"web_search", "read_webpage"}:
        for result in step.results:
            if isinstance(result.get("url"), str) and not result.get("error"):
                result["citation_key"] = _web_citation_key(result["url"])
    return step, extra


def _execute_tool_live(
    session: Session,
    run: Run,
    tool: str,
    query: str,
    reason: str,
    iteration: int,
    event_sink: ChatEventSink | None = None,
    *,
    allowed_read_urls: Collection[str] = (),
) -> tuple[ToolStep, list[WorkRecord]]:
    """Execute a network tool while publishing one mutable timeline row."""
    pending_row = _start_tool_step_live(
        session,
        run,
        tool,
        query,
        reason,
        iteration,
        event_sink,
    )
    try:
        if tool == "read_webpage" and query not in allowed_read_urls:
            step = ToolStep(
                tool=tool,
                query=query,
                reason=reason,
                results=[
                    {
                        "error": "the page URL was not present in the approved source set",
                        "error_code": "page_not_allowlisted",
                        "retryable": False,
                    }
                ],
                status="failed",
            )
            found: list[WorkRecord] = []
        else:
            step, found = _execute_tool(tool, query, reason)
        # The persisted lifecycle row must retain the dispatched tool type.
        # Connectors own the provider-normalized query they actually executed.
        step = step.model_copy(update={"tool": tool})
    except BudgetExceededError:
        failed_step = ToolStep(
            tool=tool,
            query=query,
            reason=reason,
            results=[
                {
                    "error": "the research budget was exhausted before this step could run",
                    "error_code": "budget_exceeded",
                    "retryable": False,
                }
            ],
            status="failed",
        )
        _finish_tool_step_live(
            session,
            pending_row,
            failed_step,
            iteration=iteration,
            event_sink=event_sink,
        )
        raise
    except LLMCancelledError:
        raise
    except Exception:  # noqa: BLE001 - a tool failure must not sink the turn
        step = ToolStep(
            tool=tool,
            query=query,
            reason=reason,
            results=[{"error": "the research tool could not complete this step"}],
            status="failed",
        )
        found = []
    _finish_tool_step_live(
        session,
        pending_row,
        step,
        iteration=iteration,
        event_sink=event_sink,
    )
    return step, found


def _run_quick_answer_research_agent(
    session: Session,
    run: Run,
    pool: LLMPool,
    *,
    request: str,
    history: str,
    works: list[WorkRecord],
    discovered_works: list[WorkRecord],
    steps: list[ToolStep],
    tools: dict[str, str],
    base_tool_calls: int,
    hard_tool_limit: int,
    minimum_searches: int = 0,
    expand_search_floor_after_first: bool = True,
    prior_steps: Sequence[ToolStep] = (),
    preferred_search_tool: str = "",
    note: str = "",
    source: str = "agent-research",
    event_sink: ChatEventSink | None = None,
    initial_decision: dict[str, Any] | None = None,
    plan_steps: Sequence[str] = (),
    decision_controller: Callable[[], dict[str, Any] | None] | None = None,
    web_search_budget: WebSearchCallBudget | None = None,
    trusted_read_urls: Sequence[str] = (),
    approved_web_query: str | None = None,
    require_evidence: bool = False,
) -> tuple[set[str], dict[str, Any] | None]:
    """Run the shared AgentRunner over the read-only research-tool slice.

    Specialist UI tools and every mutation remain in the established policy
    loop. The return value contains the consumed research names plus any
    specialist decision deferred to that loop, so it can continue existing
    reader, artifact and confirmation-required branches without rerouting or
    executing a research call twice. ``require_evidence`` marks a request
    that must not be answered before any evidence exists.
    """

    runner_tools = {name: tools[name] for name in _AGENT_RESEARCH_TOOLS if name in tools}
    if not runner_tools or len(steps) >= hard_tool_limit:
        return set(), None
    if web_search_budget is None:
        web_search_budget = WebSearchCallBudget(limit=WEB_SEARCH_MAX)
    research_plan = (
        build_research_plan(request)
        if minimum_searches >= MIN_RESEARCH_ANGLES and approved_web_query is None
        else None
    )

    decision_pool = _QuickAnswerResearchDecisionPool(
        pool,
        request=request,
        history=history,
        works=lambda: [*works, *discovered_works],
        steps=steps,
        tools=tools,
        runner_tool_names=set(runner_tools),
        base_tool_calls=base_tool_calls,
        minimum_searches=minimum_searches,
        expand_search_floor_after_first=expand_search_floor_after_first,
        prior_steps=prior_steps,
        note=note,
        initial_decision=initial_decision,
        preferred_search_tool=preferred_search_tool,
        decision_controller=decision_controller,
        approved_web_query=approved_web_query,
        research_plan=research_plan,
        require_evidence=require_evidence,
    )

    def handler(tool_name: str) -> Callable[[dict[str, Any]], AgentToolResult]:
        def execute(arguments: dict[str, Any]) -> AgentToolResult:
            _raise_if_chat_cancelled(pool)
            query = _runner_tool_query(tool_name, arguments)
            if not query:
                return AgentToolResult(
                    output={"error": "The tool input was incomplete."},
                    summary="This research step needs a more specific query.",
                    success=False,
                )
            if tool_name == "web_search":
                # The router sees workspace context so it may answer well, but
                # its draft is not an egress-safe search term. Re-formulate
                # every Sonar query from this turn's confirmed public request.
                query = _confirmed_public_web_query(
                    request,
                    pool,
                    steps,
                    approved_query=approved_web_query,
                    research_plan=research_plan,
                )
                if approved_web_query is not None and any(
                    step.tool == "web_search" for step in steps
                ):
                    return AgentToolResult(
                        output={"message": "The approved search has already finished."},
                        summary="Use the results of the approved search.",
                        success=True,
                    )
            elif tool_name == "find_papers" and query_requires_formulation(query, request):
                query = formulate_search_query(
                    request,
                    pool,
                    surface="academic",
                    context=(
                        f"Router draft: {query[:500]}\nRecent conversation: {history[-2_000:]}"
                    ),
                )
            bounded = _BOUNDED_SCHOLARLY_SEARCH.set(
                tool_name == "find_papers" and decision_pool.forced_search_pending
            )
            try:
                with _pool_web_search_runtime(pool, web_search_budget):
                    step, found = _execute_tool_live(
                        session,
                        run,
                        tool_name,
                        query,
                        str(arguments.get("reason") or "checking the strongest evidence lead"),
                        len(steps) + 1,
                        event_sink,
                        allowed_read_urls=_allowed_read_webpage_urls(
                            [*prior_steps, *steps],
                            trusted_urls=trusted_read_urls,
                        ),
                    )
            finally:
                _BOUNDED_SCHOLARLY_SEARCH.reset(bounded)
            steps.append(step)
            if tool_name == "web_search" and approved_web_query is not None:
                # One approval names one exact query, not a family of paid
                # model-generated refinements or repeated identical calls.
                tools.pop("web_search", None)
            if found:
                known = {work.id for work in works + discovered_works}
                fresh = [work for work in found if work.id not in known]
                discovered_works.extend(fresh)
                _attach_discovered_works(session, run, found, source=source)
                _enable_work_tools(tools)
            error = step.results[0] if step.status == "failed" and step.results else {}
            error_code = str(error.get("error_code") or "connector_failed") if error else ""
            retryable = bool(error.get("retryable"))
            if tool_name == "web_search" and web_search_failure_is_terminal(error_code):
                # Credentials, permissions and invalid requests do not improve
                # with a reformulated query. Remove the route for this turn.
                tools.pop("web_search", None)
            return AgentToolResult(
                output=step.results,
                summary=step.summary,
                success=step.status != "failed",
                error_code=error_code,
                retryable=retryable,
            )

        return execute

    agent_tools = [
        AgentTool(
            name=name,
            description=description,
            input_schema=_agent_research_schema(name),
            handler=handler(name),
            label=description.split(":", 1)[0].replace("_", " ").capitalize(),
            max_calls=(
                WEB_SEARCH_MAX
                if name == "web_search"
                else RESEARCH_SEARCH_MAX
                if name == "find_papers"
                else None
            ),
        )
        for name, description in runner_tools.items()
    ]

    def validate_final(payload: dict[str, Any]) -> AgentFinalValidation:
        required = decision_pool.required_searches()
        completed = decision_pool.coverage_search_count()
        if completed < required:
            feedback = (
                "The requested evidence coverage is not complete yet. Check another "
                "distinct source angle before synthesis."
            )
            decision_pool.validation_feedback = feedback
            return AgentFinalValidation(False, {}, feedback)
        return AgentFinalValidation(True, dict(payload))

    runner = AgentRunner(
        decision_pool,
        workspace="quick_answer",
        instructions=(
            "Choose the read-only research action that best advances the user's request. "
            "Use the available observations and reassess the requested coverage after "
            "every result. Let evidence coverage determine when the work is ready. Return "
            'final={"ready":true} only when the evidence satisfies the request and '
            "synthesis can begin."
        ),
        tools=agent_tools,
        limits=AgentLimits(
            max_iterations=max(4, hard_tool_limit - len(steps) + 4),
            max_tool_calls=max(1, hard_tool_limit - len(steps)),
            max_consecutive_failures=8,
        ),
        final_validator=validate_final,
        cancel_check=pool.cancel_check,
        plan_steps=plan_steps,
        research_plan=research_plan,
    )

    def publish_event(event: dict[str, Any]) -> None:
        # A specialist handoff is an internal phase boundary, not completion
        # of the user's requested outcome. Its real tool call remains visible
        # in the legacy policy loop immediately after the Runner returns.
        if decision_pool.deferred_decision is not None and str(event.get("event") or "").startswith(
            "checkpoint."
        ):
            return
        _publish_quick_answer_agent_event(
            session,
            run,
            event,
            event_sink=event_sink,
        )

    with agent_event_sink(publish_event):
        result = runner.run(request=request, context=note or history)
    if not result.completed:
        return set(), decision_pool.deferred_decision
    return set(runner_tools), decision_pool.deferred_decision
