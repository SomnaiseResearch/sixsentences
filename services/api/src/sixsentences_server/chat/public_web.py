"""Public web query notice, topic checks and query confirmation."""

import re
import unicodedata
from collections.abc import Sequence
from typing import Any

from sixsentences_server.agent.research_plan import ResearchPlan
from sixsentences_server.agent.search_query import formulate_search_query
from sixsentences_server.chat.types import ChatError, ToolStep
from sixsentences_server.connectors.websearch import UnsafeWebSearchQuery, scrub_query
from sixsentences_server.llm.pool import LLMPool

PUBLIC_WEB_QUERY_NOTICE_VERSION = "public-web-query-2026-09-04.1"


def validate_public_web_notice_version(value: Any) -> str | None:
    """Accept only an explicit supported notice receipt; never infer one."""

    if value is None:
        return None
    if not isinstance(value, str) or value != PUBLIC_WEB_QUERY_NOTICE_VERSION:
        raise ValueError("Unsupported public web search notice version.")
    return value


_OFFICIAL_WEB_VERIFICATION = re.compile(
    r"\b(official|offiziell\w*|documentation|docs?|dokumentation|website|"
    r"webseite|vendor|hersteller)\b",
    re.IGNORECASE,
)


_WEB_FOLLOWUP_ONLY_WORDS = frozenset(
    [
        "a",
        "about",
        "again",
        "also",
        "an",
        "and",
        "auch",
        "auf",
        "bitte",
        "browse",
        "can",
        "check",
        "continue",
        "could",
        "das",
        "dem",
        "den",
        "der",
        "die",
        "doch",
        "doc",
        "docs",
        "documentation",
        "dokumentation",
        "du",
        "einmal",
        "es",
        "for",
        "further",
        "google",
        "im",
        "in",
        "internet",
        "it",
        "jetzt",
        "kannst",
        "look",
        "mal",
        "official",
        "offiziell",
        "offizielle",
        "offiziellen",
        "mehr",
        "more",
        "nach",
        "noch",
        "nochmal",
        "now",
        "online",
        "please",
        "research",
        "schau",
        "schaue",
        "search",
        "searches",
        "see",
        "such",
        "suche",
        "suchen",
        "that",
        "the",
        "them",
        "these",
        "this",
        "those",
        "too",
        "und",
        "up",
        "web",
        "weiter",
        "would",
        "you",
        "zu",
        "zum",
        "zur",
        # Keep the browser's local-only follow-up vocabulary aligned. Qualified
        # navigation instructions are not substantive, approved public topics.
        "schauen",
        "recherchier",
        "recherchiere",
        "recherchieren",
        "prüf",
        "prüfe",
        "prüfen",
        "überprüfe",
        "nachschauen",
        "nachschlagen",
        "googel",
        "dazu",
        "darüber",
        "dafür",
        "dies",
        "diese",
        "dieses",
        "dieser",
        "ins",
        "netz",
        "mit",
        "infos",
        "informationen",
        "etwas",
        "ein",
        "eine",
        "erneut",
        "ebenfalls",
        "aktuell",
        "aktuelle",
        "aktuellen",
        "aktuellsten",
        "neueste",
        "neuesten",
        "quellen",
        "quelle",
        "offizieller",
        "insbesondere",
        "besonders",
        "speziell",
        "vor",
        "allem",
        "hierzu",
        "hierüber",
        "details",
        "detailed",
        "detail",
        "genauer",
        "genaueres",
        "topic",
        "subject",
        "especially",
        "specifically",
        "particularly",
        "including",
        "preferably",
        "authoritative",
        "reliable",
        "verify",
        "find",
        "on",
        "some",
        "information",
        "sources",
        "source",
        "latest",
        "current",
        "as",
        "well",
        "könntest",
    ]
)
_UNRESOLVED_WEB_CONTEXT_PREFIX = re.compile(
    r"^(?:(?:kannst|könntest|würdest)\s+du\s+|(?:can|could|would)\s+you\s+)?"
    r"(?:bitte\s+|please\s+)?(?:schau(?:e|en)?|such(?:e|en)?|recherchier(?:e|en)?|"
    r"prüf(?:e|en)?|check|search|look|research|browse|verify|find)\s+"
    r"(?:(?:bitte|mal|auch|noch|doch|please|also)\s+)*"
    r"(?:dazu|darüber|hierzu|hierüber|dafür|das|dies|diese|dieses|this|that|it|these|those)\b",
    re.IGNORECASE,
)
_UNRESOLVED_WEB_CONTEXT_QUESTION = re.compile(
    r"^(?:kannst|könntest|würdest)\s+du\s+(?:(?:bitte|mal|auch|noch)\s+)*"
    r"(?:dazu|darüber|hierzu|hierüber|dafür|das|dies|diese|dieses)\b",
    re.IGNORECASE,
)


def web_search_topic_required(request: str) -> bool:
    """Recognize only topic-free web commands, without inspecting private history."""

    words = set(re.findall(r"\w+", request.casefold()))
    return (
        not (words - _WEB_FOLLOWUP_ONLY_WORDS)
        or bool(_UNRESOLVED_WEB_CONTEXT_PREFIX.match(request.strip()))
        or bool(_UNRESOLVED_WEB_CONTEXT_QUESTION.match(request.strip()))
    )


def canonical_public_web_query(query: str) -> str:
    """Validate an exact user-approved query without rewriting its search terms."""

    if any(unicodedata.category(char) in {"Cc", "Cf", "Zl", "Zp"} for char in query):
        raise ValueError("Use a single line of public search terms.")
    canonical = query.strip()
    if not canonical or len(canonical) > 400:
        raise ValueError("Use between 1 and 400 characters of public search terms.")
    if web_search_topic_required(canonical):
        raise ValueError("Name the public topic you want to search for.")
    try:
        safe_query = scrub_query(canonical)
    except UnsafeWebSearchQuery as exc:
        raise ValueError(
            "Use public search terms without personal details or credentials."
        ) from exc
    if safe_query != " ".join(canonical.split()):
        # Identifier redaction must not silently turn an approved search into
        # another query. Benign spacing is normalized by the existing gateway.
        raise ValueError("Use public search terms without personal details or credentials.")
    return canonical


def _confirmed_public_web_query(
    request: str,
    pool: LLMPool,
    steps: Sequence["ToolStep"],
    *,
    approved_query: str | None = None,
    research_plan: ResearchPlan | None = None,
) -> str:
    """Use exact approved terms, or derive a query only from the attested message.

    The routing model may have seen conversation history, selected passages or
    workspace evidence in order to answer well. Its proposed web query is
    therefore never forwarded. Only this turn's separately confirmed public
    request and earlier web queries derived from that same request may reach
    the query writer or Sonar.
    """

    if approved_query is not None:
        return canonical_public_web_query(approved_query)
    if web_search_topic_required(request):
        raise ChatError("Name the public topic you want to search for.")
    previous = [step.query for step in steps if step.tool == "web_search"][-3:]
    pass_number = len(previous) + 1
    fallback_angles = (
        (
            "official documentation for the exact requested pages",
            "official reference pages for the remaining requested topics",
            "official vendor navigation to the requested reference pages",
        )
        if _OFFICIAL_WEB_VERIFICATION.search(request)
        else (
            "authoritative primary sources",
            "independent evaluation evidence",
            "recent limitations and conflicting findings",
        )
    )
    if research_plan is not None and not _OFFICIAL_WEB_VERIFICATION.search(request):
        plan_angle = research_plan.angles[min(pass_number - 1, len(research_plan.angles) - 1)]
        context = (
            f"Independent public web evidence pass {pass_number}; research angle "
            f"{plan_angle.id} ({plan_angle.label}): {plan_angle.subquestion} "
            f"Coverage criterion: {plan_angle.coverage_criterion}"
        )
        fallback_qualifier = plan_angle.label
    else:
        fallback_qualifier = fallback_angles[min(pass_number - 1, len(fallback_angles) - 1)]
        context = (
            f"Independent public web evidence pass {pass_number}; use the angle "
            f"{fallback_qualifier}."
        )
    if previous:
        context += f" Previous public web queries: {' | '.join(previous)}"
    candidate = formulate_search_query(request, pool, surface="web", context=context)
    normalized_previous = {" ".join(query.casefold().split()) for query in previous}
    if candidate and " ".join(candidate.casefold().split()) not in normalized_previous:
        return candidate

    # A provider-formatting failure or repetitive query writer must not turn
    # the research floor into duplicate paid calls. The qualifier is fixed,
    # public wording; it cannot contain chat history or workspace evidence.
    # The base is still the query writer's request-only output (or a neutral
    # fallback), so no router draft or private context can reach Sonar.
    base = candidate or "public information"
    qualifier = fallback_qualifier
    distinct = f"{base} {qualifier}"[:300]
    if " ".join(distinct.casefold().split()) not in normalized_previous:
        return distinct
    return f"{base} {qualifier} independent source"[:300]
