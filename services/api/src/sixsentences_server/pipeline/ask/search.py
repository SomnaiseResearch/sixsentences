"""Scholarly search of an ask: queries, the quick search, its reassessment, the reader's paper."""

import json
import re
from datetime import UTC, datetime
from typing import Literal

import httpx

from sixsentences_server.acquisition.arxiv import ArxivClient
from sixsentences_server.agent.search_query import formulate_search_query
from sixsentences_server.chat.discovery.constraints import paper_discovery_constraints
from sixsentences_server.chat.discovery.routing import paper_discovery_has_clear_match
from sixsentences_server.config import get_settings
from sixsentences_server.connectors.openalex import OpenAlexClient, OpenAlexError
from sixsentences_server.core.models import ReviewProtocol, WorkRecord
from sixsentences_server.core.protocol import _heuristic_query
from sixsentences_server.corpus.duckdb_store import CorpusNotSyncedError, DuckDBCorpus
from sixsentences_server.llm.base import TaskType
from sixsentences_server.llm.pool import LLMPool
from sixsentences_server.pipeline.ask.limits import ASK_DEFAULT_SOURCES, ASK_MAX_SOURCES
from sixsentences_server.pipeline.ask.prompts import _ASSESS_SYSTEM
from sixsentences_server.querylang.parser import parse_query
from sixsentences_server.ranking.scorer import rank_works

_PRIMARY_SOURCE_QUESTION = re.compile(
    r"\b(?:what\s+is|what\s+was|define|explain|introduced|origin(?:al)?|"
    r"was\s+ist|erklär\w*|definier\w*|eingeführt|ursprung)\b|"
    r"\b(?:architecture|architectur\w*|framework|method|methode|algorithm|"
    r"modell)\b",
    re.IGNORECASE,
)
_RECENT_OR_REVIEW_QUESTION = re.compile(
    r"\b(?:current|latest|recent|newest|state\s+of\s+the\s+art|review|survey|"
    r"overview|aktuell\w*|neuest\w*|forschungsstand|überblick|ueberblick|"
    r"systematic|systematisch\w*)\b",
    re.IGNORECASE,
)
_SECONDARY_SOURCE_TITLE = re.compile(
    r"\b(?:review|survey|overview|systematic|meta[- ]analysis|scoping)\b",
    re.IGNORECASE,
)

# Words that describe the interaction rather than the paper itself. They are
# removed before choosing one result for the reader, so a distinctive title
# token such as "PaperBanana" beats generic papers that merely contain
# "paper", "show" or "important".
_READER_QUERY_STOP_WORDS = {
    "about",
    "anzeigen",
    "bitte",
    "explain",
    "find",
    "finden",
    "fulltext",
    "genau",
    "gibt",
    "important",
    "ist",
    "mark",
    "markieren",
    "markier",
    "paper",
    "passages",
    "pdf",
    "please",
    "pls",
    "show",
    "stellen",
    "the",
    "there",
    "volltext",
    "what",
    "wichtigen",
    "wie",
    "with",
    "zeig",
    "zeige",
}


def _assess_material(question: str, works: list[WorkRecord], pool: LLMPool) -> str | None:
    """Reassess one loop iteration and return its next distinct query, if needed."""
    titles = "\n".join(f"- {w.title}" for w in works[:8]) or "- (nothing found)"
    prompt = f"Question: {question}\nThe academic search returned {len(works)} papers:\n{titles}"
    try:
        response = pool.complete(
            TaskType.CHAT, system=_ASSESS_SYSTEM, prompt=prompt, max_tokens=150
        )
        raw = response.text.strip()
        data = json.loads(raw[raw.find("{") : raw.rfind("}") + 1])
        if data.get("enough"):
            return None
        refined = str(data.get("refined_query") or "").strip()
        return refined[:300] or None if "\n" not in refined else None
    except Exception:  # noqa: BLE001 - reflection is optional, the answer is not
        return None


def _search_query(question: str, pool: LLMPool) -> str:
    """A precise query for the bounded research turn; heuristic keywords as backup.

    Stemmed full-text search on a raw natural-language question drifts
    off-topic (question filler outweighs the actual concepts), so a small
    model call writes the query and quotes the phrases.
    """
    return formulate_search_query(question, pool, surface="academic")


def _web_search_query(question: str, pool: LLMPool) -> str:
    """Formulate a web query instead of exposing the raw user utterance.

    The heuristic fallback still extracts topic terms; it never forwards the
    original sentence to the search provider. This matters for misspellings,
    conversational requests and prompt-like text as much as for relevance.
    """

    return formulate_search_query(question, pool, surface="web")


def _research_followup_query(
    question: str,
    previous_queries: list[str],
    pool: LLMPool,
    *,
    surface: Literal["academic", "web"],
) -> str:
    """Write a genuinely distinct search angle for an ongoing investigation."""

    pass_number = len(previous_queries) + 1
    angle = (
        "definitions, canonical terminology and primary sources"
        if pass_number == 2
        else (
            "benchmarks, empirical evaluations and limitations"
            if pass_number == 3
            else "uncovered evidence, competing explanations and recent developments"
        )
    )
    candidate = formulate_search_query(
        question,
        pool,
        surface=surface,
        context=(
            f"This is independent search angle {pass_number}. Focus on {angle}. "
            "Do not repeat or lightly paraphrase an earlier query. "
            "Earlier queries: " + " | ".join(previous_queries[-4:])
        ),
    )
    normalized_previous = {" ".join(query.casefold().split()) for query in previous_queries}
    if candidate and " ".join(candidate.casefold().split()) not in normalized_previous:
        return candidate

    # Provider formatting failures must not collapse the research contract.
    # This remains a compact search expression rather than forwarding the raw
    # conversational request to either search provider.
    topic = formulate_search_query(question, pool, surface=surface)
    suffixes = (
        "primary source terminology",
        "benchmark empirical evaluation limitations",
        "recent evidence competing approaches",
    )
    suffix = suffixes[min(max(pass_number - 2, 0), len(suffixes) - 1)]
    return f"{topic} {suffix}"[:300]


def _quick_search(
    question: str,
    primary_query: str,
    *,
    limit: int = ASK_DEFAULT_SOURCES,
) -> tuple[list[WorkRecord], str]:
    """Small relevance-ranked retrieval: live OpenAlex first, corpus fallback.

    The planned query is tried first, followed only by exact concepts the
    planner placed in quotes. The raw user sentence is deliberately never
    sent as a fallback because conversational filler and misspellings make it
    both noisy and surprising.
    """
    settings = get_settings()
    client = OpenAlexClient(mailto=settings.openalex_mailto, api_key=settings.openalex_api_key)
    result_limit = max(1, min(limit, ASK_MAX_SOURCES))
    discovery_constraints = paper_discovery_constraints(question)
    works: list[WorkRecord] = []
    seen: set[str] = set()
    # A planner may correctly identify a named paper but over-constrain it in
    # the surrounding boolean expression. If that precise query is thin, try
    # its quoted title/concept phrases without falling back to the noisy raw
    # user sentence. Example: `"PaperBanana" AND (...)` reliably
    # becomes a second, exact `PaperBanana` lookup.
    quoted_probes = [
        phrase.strip()
        for phrase in re.findall(r'"([^"\n]{3,100})"', primary_query)
        if phrase.strip()
    ]
    queries = [query for query in dict.fromkeys((primary_query, *quoted_probes)) if query]

    def has_quoted_title_hit() -> bool:
        if not quoted_probes:
            return True
        for work in works:
            normalized_title = " ".join(re.findall(r"[a-z0-9]+", work.title.lower()))
            for phrase in quoted_probes:
                normalized_phrase = " ".join(re.findall(r"[a-z0-9]+", phrase.lower()))
                # A title that merely embeds the famous title in a longer,
                # unrelated title is not the requested original.  Requiring
                # equality keeps e.g. ``Attention Is All You Need: utilizing
                # attention in drug discovery`` from stopping the exact-title
                # recovery pass.
                if normalized_phrase and normalized_title == normalized_phrase:
                    return True
        return False

    for index, query in enumerate(queries):
        try:
            # A requested publication window is a provider filter, not a
            # keyword.  Leaving ``2024 OR 2025`` inside stemmed search lets
            # older, highly cited papers crowd the bounded result page and
            # makes an otherwise valid novice request look empty after local
            # filtering.  OpenAlex supports the window natively, so apply it
            # before the candidate cap while keeping the agent-authored topic
            # query visible in the timeline.
            hits = client.search(
                query,
                limit=result_limit,
                year_from=discovery_constraints.minimum_year,
            )
        except (OpenAlexError, httpx.HTTPError):
            continue
        for work in hits:
            if work.id not in seen:
                seen.add(work.id)
                works.append(work)
        # a solid precise result set stands alone: topping it up with stemmed
        # raw-question matches drags in off-topic (and off-language) papers
        if index == 0 and len(works) >= 5 and has_quoted_title_hit():
            break
        if len(works) >= result_limit and (
            not quoted_probes or has_quoted_title_hit() or index == len(queries) - 1
        ):
            break
    if works:
        protocol = ReviewProtocol(question=primary_query, query_string=primary_query)
        prefer_primary = bool(_PRIMARY_SOURCE_QUESTION.search(question)) and not bool(
            _RECENT_OR_REVIEW_QUESTION.search(question)
        )
        ranked = rank_works(
            works,
            protocol,
            now_year=None,
            weights=(
                {"relevance": 0.45, "impact": 0.5, "recency": 0.05} if prefer_primary else None
            ),
        )
        if prefer_primary:
            ranked = sorted(
                ranked,
                key=lambda entry: (
                    entry.score
                    - (
                        0.25
                        if entry.work.work_type == "review"
                        or _SECONDARY_SOURCE_TITLE.search(entry.work.title)
                        else 0.0
                    )
                ),
                reverse=True,
            )
        ordered = [entry.work for entry in ranked[:result_limit]]
        if prefer_primary and ordered:
            ordered[0] = _reconcile_primary_preprint(ordered[0])
        return ordered, "openalex-live"
    try:  # keyless/offline fallback: the local corpus with a heuristic query
        corpus = DuckDBCorpus(settings.corpus_dir)
        hits = corpus.search(parse_query(_heuristic_query(question)), limit=result_limit)
        return hits, corpus.version().version
    except (CorpusNotSyncedError, Exception):  # noqa: BLE001 - no sources is survivable
        return [], "none"


def _reconcile_primary_preprint(work: WorkRecord) -> WorkRecord:
    """Repair a suspicious recent deposit from an exact arXiv title match.

    This is intentionally narrow: only a highly cited, very recent preprint is
    checked.  A much older exact-title arXiv record is strong evidence that the
    index row inherited deposit metadata rather than the original publication
    metadata.  Failure is harmless and leaves the source untouched.
    """
    current_year = datetime.now(UTC).year
    if (
        # OpenAlex occasionally leaves ``type`` empty on replacement/deposit
        # records even though the exact-title result is the well-known arXiv
        # preprint.  Treat an explicit non-preprint type as authoritative, but
        # allow missing type metadata to be reconciled from arXiv.
        work.work_type not in (None, "preprint")
        or work.cited_by_count < 500
        or work.year is None
        or work.year < current_year - 2
    ):
        return work
    try:
        entry = ArxivClient(max_results=5).resolve_exact_title(work.title)
    except Exception:  # noqa: BLE001 - reconciliation must never sink retrieval
        return work
    if entry is None or entry.year is None or work.year - entry.year < 3:
        return work
    arxiv_url = f"https://arxiv.org/abs/{entry.arxiv_id}"
    return work.model_copy(
        update={
            "year": entry.year,
            "doi": f"10.48550/arXiv.{entry.arxiv_id}",
            "arxiv_id": entry.arxiv_id,
            "oa_status": "green",
            "oa_url": arxiv_url,
            "oa_landing_url": arxiv_url,
            "pdf_url": f"https://export.arxiv.org/pdf/{entry.arxiv_id}",
            "oa_license": work.oa_license or "arxiv",
            "oa_version": work.oa_version or "submittedVersion",
        }
    )


def _reader_target(question: str, works: list[WorkRecord]) -> WorkRecord | None:
    """Choose the central discovered work for the split reader.

    Retrieval order remains the final tie-breaker, but exact distinctive title
    tokens and a usable OA location make the intended paper win. The planner
    has already decided whether opening a paper is useful; this helper only
    chooses *which* paper, never whether to open one.
    """
    if not works:
        return None
    query_tokens = {
        token
        for token in re.findall(r"[a-z0-9]+", question.lower())
        if len(token) > 2 and token not in _READER_QUERY_STOP_WORDS
    }
    explicit_title_hints = {
        match.group(1).casefold()
        for match in re.finditer(
            r"\b([a-z0-9äöüß-]{5,})\s+(?:paper|artikel|studie)\b",
            question,
            re.IGNORECASE,
        )
    }

    def score(item: tuple[int, WorkRecord]) -> tuple[int, int, int, int, int, int, int]:
        index, work = item
        title_tokens = set(re.findall(r"[a-z0-9]+", work.title.lower()))
        overlap = query_tokens & title_tokens
        distinctive = max((len(token) for token in overlap), default=0)
        # A beginner-style title description such as ``the attention paper``
        # is stronger than a related work whose abstract merely discusses
        # attention. Keep this signal separate from the broader clear-match
        # heuristic, otherwise a longer generic word such as ``transformer``
        # can make a secondary paper win the reader slot.
        direct_title_hint = len(explicit_title_hints & title_tokens)
        # Named-paper requests must not be hijacked by a related paper whose
        # title happens to contain a longer generic word. For example,
        # ``the attention paper without RNNs`` should open *Attention Is All
        # You Need*, not *Informer*, merely because ``transformer`` is longer
        # than ``attention``. The shared discovery matcher recognises exact,
        # half-remembered and beginner-style title hints while rejecting a
        # generic single-token overlap.
        clear_named_match = int(paper_discovery_has_clear_match(question, [work]))
        # A direct PDF/arXiv identifier beats a landing page when duplicate
        # index records describe the same paper. This avoids an unnecessary
        # DOI/HTML hop and makes the reader feel immediate.
        oa_ready = (
            2 if work.pdf_url or work.arxiv_id else int(bool(work.oa_landing_url or work.oa_url))
        )
        # Retrieval rank is intentionally last: relevance must beat position,
        # while stable order still resolves otherwise identical candidates.
        return (
            direct_title_hint,
            clear_named_match,
            int(bool(overlap)),
            distinctive,
            len(overlap),
            oa_ready,
            -index,
        )

    return max(enumerate(works), key=score)[1]
