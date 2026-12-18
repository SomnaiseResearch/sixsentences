"""The plan step: the agent decides what an ask-mode answer needs.

Intent routing is a model decision, not a keyword match: "schau mal im netz was
es dazu gibt" wants the web without saying "web", "wie führe ich das im
Verzeichnis an" wants a citation without saying "cite". The regex heuristics
here survive only as the fallback when the routing call fails.
"""

import json
import re
from dataclasses import dataclass

from sixsentences_server.agent.actions import (
    analytical_chart_kind,
    workspace_action_types_requested,
)
from sixsentences_server.chat.discovery.topics import explicit_paper_discovery_request
from sixsentences_server.chat.intents import _CITE_FORMAT, _SAVE_PAPER_ASK, _SHOW_PAPER_ASK
from sixsentences_server.llm.base import TaskType
from sixsentences_server.llm.pool import LLMPool
from sixsentences_server.pipeline.ask.intents import (
    _CITE_WISH,
    _COMPARE_WISH,
    _EXPLICIT_PAPER_SEARCH,
    _EXPLICIT_WEB_WISH,
    _LITERATURE_WISH,
    _PAPER_OVERVIEW_WISH,
    _SOURCE_CARD_WISH,
    _TABLE_WISH,
    _URL_IN_QUESTION,
    _WEB_WISH,
)
from sixsentences_server.pipeline.ask.limits import (
    ASK_DEFAULT_SOURCES,
    ASK_MAX_SOURCES,
    MAX_COMPARISON_PAPERS,
)
from sixsentences_server.pipeline.ask.prompts import _PLAN_SYSTEM

_COMPARISON_COUNTS = {
    "two": 2,
    "zwei": 2,
    "three": 3,
    "drei": 3,
    "four": 4,
    "vier": 4,
    "five": 5,
    "fünf": 5,
    "funf": 5,
    "six": 6,
    "sechs": 6,
    "seven": 7,
    "sieben": 7,
    "eight": 8,
    "acht": 8,
    "nine": 9,
    "neun": 9,
    "ten": 10,
    "zehn": 10,
    "eleven": 11,
    "elf": 11,
    "twelve": 12,
    "zwölf": 12,
    "zwoelf": 12,
    "thirteen": 13,
    "dreizehn": 13,
    "fourteen": 14,
    "vierzehn": 14,
    "fifteen": 15,
    "fünfzehn": 15,
    "funfzehn": 15,
    "sixteen": 16,
    "sechzehn": 16,
    "seventeen": 17,
    "siebzehn": 17,
    "eighteen": 18,
    "achtzehn": 18,
    "nineteen": 19,
    "neunzehn": 19,
    "twenty": 20,
    "zwanzig": 20,
}


@dataclass
class AskPlan:
    academic_search: bool
    web_search: bool
    search_query: str
    web_query: str
    chart: bool
    chart_kind: str | None
    cite: bool
    show_paper: bool
    save_paper: bool
    compare_papers: bool
    table: bool
    compare_count: int
    source_count: int
    table_columns: list[str]
    planner: str  # "model" | "heuristic" — recorded in the audit trail


def _explicit_comparison_count(question: str) -> int | None:
    lowered = question.lower()
    numeric = re.search(
        r"\b([2-9]|[1-4]\d|50)\b(?=[^.!?\n]{0,64}\b"
        r"(?:paper\w*|stud(?:y|ies|ie|ien)\w*|"
        r"prim(?:ä|ae)r(?:arbeit|quelle)\w*|forschungsarbeit\w*)\b)",
        lowered,
    )
    if numeric:
        return int(numeric.group(1))
    for word, count in _COMPARISON_COUNTS.items():
        if re.search(
            rf"\b{re.escape(word)}\b(?=[^.!?\n]{{0,64}}\b"
            r"(?:paper\w*|stud(?:y|ies|ie|ien)\w*|"
            r"prim(?:ä|ae)r(?:arbeit|quelle)\w*|forschungsarbeit\w*)\b)",
            lowered,
        ):
            return count
    return None


def _requested_comparison_count(question: str) -> int:
    explicit = _explicit_comparison_count(question)
    if explicit is not None:
        return explicit
    return 8 if _PAPER_OVERVIEW_WISH.search(question) else 3


def _explicit_source_count(question: str) -> int | None:
    match = re.search(
        r"\b(\d{1,3})\b(?=[^.!?\n]{0,64}\b"
        r"(?:paper\w*|stud(?:y|ies|ie|ien)\w*|source\w*|quell\w*|"
        r"prim(?:ä|ae)r(?:arbeit|quelle)\w*|forschungsarbeit\w*)\b)",
        question.casefold(),
    )
    if match is None:
        return None
    return max(1, min(ASK_MAX_SOURCES, int(match.group(1))))


def _requested_source_count(question: str) -> int:
    explicit = _explicit_source_count(question)
    if explicit is not None:
        return explicit
    if re.search(
        r"\b(?:comprehensive|exhaustive|broad|umfangreich\w*|umfassend\w*|"
        r"gründlich\w*|vollständig\w*)\b",
        question,
        re.IGNORECASE,
    ):
        return 50
    if _PAPER_OVERVIEW_WISH.search(question):
        return ASK_DEFAULT_SOURCES
    return 8


def _heuristic_plan(question: str, *, attached: bool, web_available: bool) -> AskPlan:
    """The pre-agent keyword behaviour, kept as the fallback."""
    wants_overview = bool(_PAPER_OVERVIEW_WISH.search(question))
    wants_table = bool(_TABLE_WISH.search(question)) or wants_overview
    wants_comparison = bool(_COMPARE_WISH.search(question)) or wants_table
    workspace_types = set(workspace_action_types_requested(question))
    chart_kind = analytical_chart_kind(question)
    return AskPlan(
        academic_search=not attached or bool(_LITERATURE_WISH.search(question)),
        web_search=web_available and (not attached or bool(_WEB_WISH.search(question))),
        search_query="",
        web_query="",
        chart=chart_kind is not None and "create_visual" not in workspace_types,
        chart_kind=chart_kind,
        cite=bool(
            _CITE_FORMAT.search(question)
            or _CITE_WISH.search(question)
            or _SOURCE_CARD_WISH.search(question)
        ),
        show_paper=bool(_SHOW_PAPER_ASK.search(question)),
        save_paper=bool(_SAVE_PAPER_ASK.search(question)),
        compare_papers=wants_comparison,
        table=wants_table,
        compare_count=_requested_comparison_count(question),
        source_count=_requested_source_count(question),
        table_columns=[],
        planner="heuristic",
    )


def _plan_ask(
    question: str,
    pool: LLMPool,
    *,
    attached_title: str | None,
    web_available: bool,
) -> AskPlan:
    """Create the initial adaptive plan; any routing hiccup falls back safely."""
    fallback = _heuristic_plan(
        question, attached=attached_title is not None, web_available=web_available
    )
    prompt = (
        f"Question: {question}\n"
        f"Attached document: {attached_title or 'none'}\n"
        f"Web search available: {'yes' if web_available else 'no'}"
    )
    try:
        response = pool.complete(TaskType.CHAT, system=_PLAN_SYSTEM, prompt=prompt, max_tokens=250)
        raw = response.text.strip()
        start, end = raw.find("{"), raw.rfind("}")
        data = json.loads(raw[start : end + 1])
        planned_show_paper = bool(data.get("show_paper")) or fallback.show_paper
        planned_save_paper = bool(data.get("save_paper")) or fallback.save_paper
        planned_table = bool(data.get("table")) or fallback.table
        planned_comparison = (
            bool(data.get("compare_papers")) or fallback.compare_papers or planned_table
        )
        raw_compare_count = data.get("compare_count", fallback.compare_count)
        try:
            compare_count = max(
                2,
                min(MAX_COMPARISON_PAPERS, int(raw_compare_count)),
            )
        except (TypeError, ValueError):
            compare_count = fallback.compare_count
        if _explicit_comparison_count(question) is not None or fallback.compare_count != 3:
            compare_count = fallback.compare_count
        raw_source_count = data.get("source_count", fallback.source_count)
        try:
            source_count = max(1, min(ASK_MAX_SOURCES, int(raw_source_count)))
        except (TypeError, ValueError):
            source_count = fallback.source_count
        if _explicit_source_count(question) is not None:
            source_count = fallback.source_count
        source_count = max(source_count, compare_count)
        table_columns = [
            str(column).strip()[:80]
            for column in (data.get("table_columns") or [])
            if str(column).strip()
        ][:8]
        if planned_table and not table_columns and _PAPER_OVERVIEW_WISH.search(question):
            table_columns = [
                "Year",
                "Research focus",
                "Method",
                "Sample or data",
                "Main finding",
                "Limitation",
            ]
        workspace_types = set(workspace_action_types_requested(question))
        raw_chart_kind = str(data.get("chart_kind") or "").strip()
        planned_chart_kind = (
            raw_chart_kind
            if raw_chart_kind
            in {
                "works_by_year",
                "verdicts",
                "top_venues",
                "top_cited",
                "prisma_funnel",
            }
            else fallback.chart_kind
        )
        planned_chart = fallback.chart or (
            bool(data.get("chart"))
            and planned_chart_kind is not None
            and not planned_table
            and not planned_comparison
            and "create_visual" not in workspace_types
        )
        plan = AskPlan(
            academic_search=(
                bool(data.get("academic_search", fallback.academic_search))
                or (attached_title is None and (planned_show_paper or planned_save_paper))
            ),
            web_search=web_available and bool(data.get("web_search", fallback.web_search)),
            search_query=str(data.get("search_query") or "")[:300],
            web_query=str(data.get("web_query") or "")[:200],
            # ORed with the keyword wish: an explicit ask must never be lost
            # to a routing miss, only gained
            # An explicit table is not a chart. This prevents a planner from
            # adding a generic year plot to a requested evidence matrix.
            chart=planned_chart,
            chart_kind=planned_chart_kind if planned_chart else None,
            cite=bool(data.get("cite")) or fallback.cite,
            show_paper=planned_show_paper,
            save_paper=planned_save_paper,
            compare_papers=planned_comparison,
            table=planned_table,
            compare_count=compare_count,
            source_count=source_count,
            table_columns=table_columns,
            planner="model",
        )
        if "\n" in plan.search_query:
            plan.search_query = ""
        return plan
    except Exception:  # noqa: BLE001 - routing must never sink the answer
        return fallback


def _align_plan_with_workspace_outcome(
    question: str,
    plan: AskPlan,
    *,
    workspace_types: tuple[str, ...],
) -> AskPlan:
    """Skip unrelated retrieval when the native outcome is already clear.

    A user asking for a survey, figure or manuscript should immediately see
    that editable outcome. Search remains part of the same flow only when the
    request explicitly asks to find/compare material, open a paper, or inspect
    a URL. This prevents the feature handoff from feeling like a literature
    question and avoids irrelevant web research before the useful UI appears.
    """
    if not workspace_types:
        return plan
    explicit_paper_action = bool(
        _SHOW_PAPER_ASK.search(question)
        or _SAVE_PAPER_ASK.search(question)
        or _EXPLICIT_PAPER_SEARCH.search(question)
        or explicit_paper_discovery_request(question)
    )
    evidence_requested = bool(
        plan.compare_papers
        or explicit_paper_action
        or _EXPLICIT_WEB_WISH.search(question)
        or _URL_IN_QUESTION.search(question)
    )
    if evidence_requested:
        return plan
    # A routing model may infer that opening one representative paper would
    # be helpful for almost any scientific figure. For a native workspace
    # request that inference creates a long, surprising detour through
    # retrieval and the PDF reader. Only an explicit paper action survives
    # this boundary; otherwise the requested editable outcome comes first.
    plan.show_paper = False
    plan.save_paper = False
    plan.academic_search = False
    plan.web_search = False
    plan.search_query = ""
    plan.web_query = ""
    return plan
