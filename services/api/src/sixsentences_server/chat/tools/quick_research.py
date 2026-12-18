"""The decision pool and helpers that steer the quick-answer research agent."""

import json
import time
from collections.abc import Callable, Sequence
from types import SimpleNamespace
from typing import Any, Literal

from sixsentences_server.agent.research_plan import ResearchPlan
from sixsentences_server.agent.search_query import (
    formulate_search_query,
    query_requires_formulation,
)
from sixsentences_server.chat.limits import (
    FORCED_EVIDENCE_WINDOW_SECONDS,
    RESEARCH_SEARCH_MAX,
    RESEARCH_SEARCH_MIN,
    SEARCHES_WITHOUT_EVIDENCE_LIMIT,
    WEB_METADATA_READ_MAX,
    WEB_SEARCH_MAX,
)
from sixsentences_server.chat.tools.decision import (
    _decide_tool,
    _extension_allowed,
    _search_call_count,
    _web_search_call_count,
)
from sixsentences_server.chat.turns import _raise_if_chat_cancelled
from sixsentences_server.chat.types import ToolStep
from sixsentences_server.chat.work_ids import _WORK_ID_TOKEN
from sixsentences_server.core.models import WorkRecord
from sixsentences_server.core.net import is_public_http_url
from sixsentences_server.llm.pool import LLMPool

_AGENT_RESEARCH_TOOLS = (
    "web_search",
    "find_papers",
    "read_webpage",
    "citation_graph",
    "author_lookup",
)
_EVIDENCE_SEARCH_TOOLS = frozenset({"find_papers", "web_search"})


def _agent_research_schema(tool: str) -> dict[str, Any]:
    """Return the small input contract for a read-only research tool."""

    if tool == "read_webpage":
        return {
            "type": "object",
            "properties": {
                "url": {"type": "string", "minLength": 1, "maxLength": 4_096},
                "reason": {"type": "string", "maxLength": 600},
            },
            "required": ["url"],
            "additionalProperties": False,
        }
    if tool == "citation_graph":
        return {
            "type": "object",
            "properties": {
                "work_id": {"type": "string", "minLength": 1, "maxLength": 200},
                "direction": {
                    "type": "string",
                    "enum": ["citing", "references"],
                },
                "reason": {"type": "string", "maxLength": 600},
            },
            "required": ["work_id", "direction"],
            "additionalProperties": False,
        }
    return {
        "type": "object",
        "properties": {
            "query": {"type": "string", "minLength": 1, "maxLength": 2_000},
            "reason": {"type": "string", "maxLength": 600},
        },
        "required": ["query"],
        "additionalProperties": False,
    }


def _runner_tool_query(tool: str, arguments: dict[str, Any]) -> str:
    """Flatten one validated AgentRunner input for the existing executors."""

    if tool == "read_webpage":
        return str(arguments.get("url") or arguments.get("query") or "").strip()
    if tool == "citation_graph":
        raw_direction = str(arguments.get("direction") or "citing").strip()
        direction = {
            "citing": "cites",
            "cites": "cites",
            "references": "cited_by",
            "cited_by": "cited_by",
        }.get(raw_direction, "cites")
        work_id = str(arguments.get("work_id") or "").strip()
        return f"{direction}:{work_id}" if work_id else ""
    return str(arguments.get("query") or "").strip()


def _pending_public_web_read(
    steps: Sequence[ToolStep],
    approved_query: str | None,
) -> dict[str, Any] | None:
    """Read leading textless hits from this turn's exact approved search only."""

    if approved_query is None:
        return None
    search = next(
        (
            step
            for step in reversed(steps)
            if step.tool == "web_search"
            and step.status == "completed"
            and step.query == approved_query
        ),
        None,
    )
    if search is None:
        return None
    # An attempted URL is consumed even on failure: automatic hydration must
    # never retry a blocked/offline page indefinitely or invent a sibling URL.
    attempted = {step.query.strip() for step in steps if step.tool == "read_webpage"}
    ranked: dict[str, dict[str, Any]] = {}
    for item in search.results:
        url = item.get("url")
        if (
            not isinstance(url, str)
            or not url.strip()
            or item.get("error")
            or not is_public_http_url(url.strip(), resolve=False)
        ):
            continue
        ranked.setdefault(url.strip(), item)
        if len(ranked) == WEB_METADATA_READ_MAX:
            break
    for url, item in ranked.items():
        if url in attempted or any(
            str(item.get(key) or "").strip() for key in ("snippet", "description", "excerpt")
        ):
            continue
        return {
            "action": "tool",
            "tool": "read_webpage",
            "url": url,
            "reason": "Read the source content before relying on this search result.",
            "continue_research": True,
            "extension_reason": "insufficient_evidence",
        }
    return None


def _evidence_bearing_search(step: ToolStep) -> bool:
    """Whether one search receipt carries traceable evidence."""

    if step.status != "completed" or not step.results:
        return False
    if step.tool == "find_papers":
        return any(
            not result.get("error")
            and _WORK_ID_TOKEN.fullmatch(str(result.get("id") or "")) is not None
            for result in step.results
        )
    if step.tool == "web_search":
        return any(
            not result.get("error")
            and isinstance(result.get("url"), str)
            and is_public_http_url(str(result["url"]), resolve=False)
            for result in step.results
        )
    return False


class _QuickAnswerResearchDecisionPool:
    """Adapt the established router contract to :class:`AgentRunner`.

    The underlying model still receives the complete current tool catalog and
    every persisted ``ToolStep`` observation through ``_decide_tool``.  This
    adapter normalizes its existing flat JSON into the provider-neutral
    Decide -> Act -> Observe contract used by the shared runner. It also keeps
    the evidence rules: a search the router asks for on a surface this turn
    withholds runs once on the offered surface, a request that needs evidence
    does not finish before any evidence exists while a bounded number of
    searches can still find some, and no coverage floor demands more searches
    once two of this turn's searches added nothing.
    """

    def __init__(
        self,
        pool: LLMPool,
        *,
        request: str,
        history: str,
        works: Callable[[], list[WorkRecord]],
        steps: list[ToolStep],
        tools: dict[str, str],
        runner_tool_names: set[str],
        base_tool_calls: int,
        minimum_searches: int,
        expand_search_floor_after_first: bool,
        prior_steps: Sequence[ToolStep] = (),
        note: str = "",
        initial_decision: dict[str, Any] | None = None,
        preferred_search_tool: str = "",
        decision_controller: Callable[[], dict[str, Any] | None] | None = None,
        approved_web_query: str | None = None,
        research_plan: ResearchPlan | None = None,
        require_evidence: bool = False,
    ) -> None:
        self.pool = pool
        self.request = request
        self.history = history
        self.works = works
        self.steps = steps
        self.tools = tools
        self.runner_tool_names = runner_tool_names
        self.base_tool_calls = base_tool_calls
        self.minimum_searches = minimum_searches
        self.expand_search_floor_after_first = expand_search_floor_after_first
        self.prior_steps = list(prior_steps)
        self.note = note
        self.initial_decision = dict(initial_decision) if initial_decision else None
        self.preferred_search_tool = preferred_search_tool
        self.decision_controller = decision_controller
        self.approved_web_query = approved_web_query
        self.research_plan = research_plan
        self.require_evidence = require_evidence
        self.validation_feedback = ""
        self.deferred_decision: dict[str, Any] | None = None
        self.started_at = time.monotonic()
        self.withheld_search_redirected = False
        self.forced_search_pending = False

    def complete(self, _task: object, **_kwargs: object) -> SimpleNamespace:
        """Return one runner-shaped decision after observing current steps."""

        _raise_if_chat_cancelled(self.pool)
        self.forced_search_pending = False
        available = dict(self.tools)
        if _search_call_count(self.steps) >= RESEARCH_SEARCH_MAX:
            available.pop("web_search", None)
            available.pop("find_papers", None)
        elif _web_search_call_count(self.steps) >= WEB_SEARCH_MAX:
            available.pop("web_search", None)
        runner_available = {
            name: description
            for name, description in available.items()
            if name in self.runner_tool_names
        }

        feedback = self.validation_feedback
        self.validation_feedback = ""
        if self.initial_decision is not None:
            decision: dict[str, Any] | None = self.initial_decision
            self.initial_decision = None
        else:
            decision = self.decision_controller() if self.decision_controller else None
            if decision is None:
                research_plan_note = (
                    "Bounded research plan: "
                    + json.dumps(
                        self.research_plan.to_metadata(),
                        ensure_ascii=False,
                        sort_keys=True,
                    )
                    if self.research_plan is not None
                    else ""
                )
                decision = _decide_tool(
                    self.pool,
                    self.request,
                    self.history,
                    self.works(),
                    self.steps,
                    available,
                    note="\n\n".join(
                        part for part in (self.note, research_plan_note, feedback) if part
                    ),
                    extension_gate=len(self.steps) >= self.base_tool_calls,
                )

        offered = self._offered_search_decision(decision, runner_available)
        redirected = bool(offered is not decision and offered and offered.get("action") == "tool")
        decision = offered
        required_searches = self.required_searches()
        if (
            not redirected
            and self.coverage_search_count() < required_searches
            and (bool(feedback) or bool(decision and decision.get("action") == "tool"))
        ):
            decision = self._ensure_search_decision(decision, runner_available)
        if self._needs_first_evidence(decision, runner_available):
            decision = self._ensure_search_decision(decision, runner_available)
            self.forced_search_pending = decision.get("tool") == "find_papers"

        if (
            decision
            and decision.get("action") == "tool"
            and len(self.steps) >= self.base_tool_calls
            and not _extension_allowed(decision)
            and _search_call_count(self.steps) >= required_searches
        ):
            decision = {"action": "answer"}

        normalized = self._runner_decision(decision, runner_available)
        return SimpleNamespace(text=json.dumps(normalized, ensure_ascii=False))

    def required_searches(self) -> int:
        """Return the coverage floor for the observations collected so far.

        Once two of this turn's searches added no evidence, further searches
        are unlikely to help, so the floor accepts the coverage already reached.
        An approved one-shot web query satisfies the floor as soon as it ran;
        its scope is that one query, so an empty result is not widened into
        scholarly searches.
        """

        required = self.minimum_searches
        if self.research_plan is not None:
            required = max(
                required,
                self.research_plan.coverage.minimum_covered_angles,
            )
        if self.expand_search_floor_after_first and self.coverage_search_count():
            required = max(required, RESEARCH_SEARCH_MIN)
        if self.searches_without_evidence() >= SEARCHES_WITHOUT_EVIDENCE_LIMIT or (
            self.approved_web_query is not None
            and any(step.tool == "web_search" for step in self.steps)
        ):
            required = min(required, self.coverage_search_count())
        return required

    def coverage_search_count(self) -> int:
        """Count only successful search receipts with traceable evidence."""

        if self.approved_web_query is not None:
            # Historical evidence cannot stand in for the one exact search
            # the user has just approved in this turn.
            return sum(
                step.tool == "web_search" and _evidence_bearing_search(step) for step in self.steps
            )
        return sum(
            step.tool in _EVIDENCE_SEARCH_TOOLS and _evidence_bearing_search(step)
            for step in [*self.prior_steps, *self.steps]
        )

    def searches_without_evidence(self) -> int:
        """Count this turn's searches that added no evidence, failed ones included."""

        return sum(
            step.tool in _EVIDENCE_SEARCH_TOOLS and not _evidence_bearing_search(step)
            for step in self.steps
        )

    def _has_evidence(self) -> bool:
        """Whether any source, search receipt or page read can ground the answer."""

        if self.works() or self.coverage_search_count():
            return True
        return any(
            step.tool == "read_webpage"
            and step.status == "completed"
            and any(
                isinstance(result.get("url"), str) and not result.get("error")
                for result in step.results
            )
            for step in self.steps
        )

    def _needs_first_evidence(
        self,
        decision: dict[str, Any] | None,
        available: dict[str, str],
    ) -> bool:
        """Whether a finish must become a search because nothing grounds it yet.

        This applies to requests that need evidence, only while a search
        surface is offered and only within a short window of the turn. It
        stops after a failed search (a timeout, a refused or unconfigured
        index), after two searches that found nothing, and after an approved
        one-shot web query, whose scope a scholarly search must not widen.
        """

        return bool(
            self.require_evidence
            and self.approved_web_query is None
            and (not decision or decision.get("action") != "tool")
            and _EVIDENCE_SEARCH_TOOLS.intersection(available)
            and self.searches_without_evidence() < SEARCHES_WITHOUT_EVIDENCE_LIMIT
            and not any(
                step.tool in _EVIDENCE_SEARCH_TOOLS and step.status == "failed"
                for step in self.steps
            )
            and time.monotonic() - self.started_at < FORCED_EVIDENCE_WINDOW_SECONDS
            and not self._has_evidence()
        )

    def _offered_search_decision(
        self,
        decision: dict[str, Any] | None,
        available: dict[str, str],
    ) -> dict[str, Any] | None:
        """Keep a search the router asks for on the surface this turn offers.

        The router may name a search surface that this turn withholds, for
        example web search without the user's explicit request and
        confirmation. That is a request for evidence, not a specialist
        handoff, so it runs on the offered surface with a query formulated for
        that surface. Nothing is sent to the withheld provider. This happens
        once per turn; a repeated choice of the withheld surface counts as an
        answer. A surface that is offered but has used its budget keeps the
        existing budget handling.
        """

        tool = str((decision or {}).get("tool") or "")
        if (
            not decision
            or decision.get("action") != "tool"
            or tool not in _EVIDENCE_SEARCH_TOOLS
            or tool in self.runner_tool_names
            or not _EVIDENCE_SEARCH_TOOLS.intersection(available)
        ):
            return decision
        if self.withheld_search_redirected:
            return {"action": "answer"}
        self.withheld_search_redirected = True
        return self._ensure_search_decision({"action": "tool", "tool": tool}, available)

    def _ensure_search_decision(
        self,
        decision: dict[str, Any] | None,
        available: dict[str, str],
    ) -> dict[str, Any]:
        previous_steps = [
            step
            for step in [*self.prior_steps, *self.steps]
            if step.tool in {"find_papers", "web_search"}
        ]
        proposed_tool = str((decision or {}).get("tool") or "")
        if self.approved_web_query is not None and "web_search" in available:
            proposed_tool = "web_search"
        if proposed_tool not in {"find_papers", "web_search"} or proposed_tool not in available:
            if self.preferred_search_tool in available:
                proposed_tool = self.preferred_search_tool
            elif previous_steps and previous_steps[-1].tool in available:
                proposed_tool = previous_steps[-1].tool
            elif "web_search" in available:
                proposed_tool = "web_search"
            else:
                proposed_tool = "find_papers"

        # Identical words can be a useful cross-surface check (for example an
        # academic index plus the vendor's official web documentation). Only
        # suppress a query already sent to the same retrieval surface.
        previous_queries = [step.query for step in previous_steps if step.tool == proposed_tool]
        raw_query = str((decision or {}).get("query") or "").strip()
        surface: Literal["academic", "web"] = "web" if proposed_tool == "web_search" else "academic"
        pass_number = len(previous_steps) + 1
        plan_angle = (
            self.research_plan.angles[min(pass_number - 1, len(self.research_plan.angles) - 1)]
            if self.research_plan is not None
            else None
        )
        fallback_angles = (
            "authoritative primary sources",
            "independent evaluation evidence",
            "recent limitations and conflicting findings",
        )
        angle_context = (
            (
                f"Research angle {plan_angle.id} ({plan_angle.label}): "
                f"{plan_angle.subquestion}\nCoverage criterion: "
                f"{plan_angle.coverage_criterion}"
            )
            if plan_angle is not None
            else (
                "Use a distinct angle: "
                f"{fallback_angles[min(pass_number - 1, len(fallback_angles) - 1)]}."
            )
        )
        if surface == "web" and self.approved_web_query is not None:
            raw_query = self.approved_web_query
        elif surface == "web":
            # The router saw conversation history and may echo a transcript,
            # upload or selected passage into its draft. Re-write every Sonar
            # query solely from the attested current request. Prior turns are
            # deliberately excluded because consent is per request.
            previous_queries = [step.query for step in self.steps if step.tool == "web_search"]
            raw_query = formulate_search_query(
                self.request,
                self.pool,
                surface="web",
                context=(
                    f"Evidence-search pass {len(previous_queries) + 1}; {angle_context}\n"
                    f"Previous public web queries: {' | '.join(previous_queries[-3:])}"
                ),
            )
        elif not raw_query or query_requires_formulation(raw_query, self.request):
            raw_query = formulate_search_query(
                self.request,
                self.pool,
                surface=surface,
                context=(
                    f"Evidence-search pass {pass_number}; {angle_context}\n"
                    f"Previous queries: {' | '.join(previous_queries[-3:])}\n"
                    f"Recent conversation: {self.history[-2_000:]}"
                ),
            )
        normalized_previous = {
            " ".join(previous.casefold().split()) for previous in previous_queries
        }
        if (self.approved_web_query is None or surface != "web") and " ".join(
            raw_query.casefold().split()
        ) in normalized_previous:
            topic = (
                previous_queries[0]
                if previous_queries
                else ("public information" if surface == "web" else self.request)
            )
            angle_label = (
                plan_angle.label
                if plan_angle is not None
                else fallback_angles[min(pass_number - 1, len(fallback_angles) - 1)]
            )
            raw_query = f'"{topic}" {angle_label}'[:240]
        return {
            "action": "tool",
            "tool": proposed_tool,
            "query": raw_query,
            "reason": str((decision or {}).get("reason") or "").strip()
            or f"checking a distinct {surface} evidence angle ({pass_number})",
        }

    def _runner_decision(
        self,
        decision: dict[str, Any] | None,
        available: dict[str, str],
    ) -> dict[str, Any]:
        if decision and decision.get("tool") == "read_webpage":
            requested_url = _runner_tool_query("read_webpage", decision)
            if any(
                step.tool == "read_webpage"
                and step.status == "completed"
                and step.query.strip() == requested_url
                for step in self.steps
            ):
                # A new narration does not make the same successful URL read
                # new evidence. Hand its existing receipt to synthesis instead
                # of consuming the turn on repeated reads. validate_final still
                # enforces any outstanding research-coverage requirement.
                decision = {"action": "answer"}
        if (not decision or decision.get("action") != "tool") and "read_webpage" in available:
            decision = _pending_public_web_read(self.steps, self.approved_web_query) or decision
        if not decision or decision.get("action") != "tool":
            return {
                "action": "finish",
                "update": "The collected evidence is ready for the final answer.",
                "final": {
                    "ready": True,
                    "searches_completed": _search_call_count(self.steps),
                },
            }
        tool = str(decision.get("tool") or "")
        if tool not in available:
            deferred = bool(tool and tool not in self.runner_tool_names)
            if deferred:
                # The complete Quick Answer catalog remains visible to the
                # router. A specialist choice is handed to the established
                # policy loop instead of being mistaken for a prose finish.
                self.deferred_decision = dict(decision)
            return {
                "action": "finish",
                "update": (
                    "The request is ready for its matching specialist action."
                    if deferred
                    else "The available research steps are complete."
                ),
                "final": {
                    "ready": True,
                    "searches_completed": _search_call_count(self.steps),
                    "deferred": deferred,
                },
            }
        arguments = {
            key: value
            for key, value in decision.items()
            if key
            not in {
                "action",
                "tool",
                "reason",
                "continue_research",
                "extension_reason",
                "_query_ready",
            }
        }
        reason = str(decision.get("reason") or "").strip()
        return {
            "action": "tool",
            "update": reason or f"Use {tool.replace('_', ' ')} for the next evidence step.",
            "tool": tool,
            "arguments": arguments,
        }
