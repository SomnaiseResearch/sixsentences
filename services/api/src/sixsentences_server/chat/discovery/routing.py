"""Routing decisions and follow-up queries for paper discovery."""

import re
from collections.abc import Sequence
from typing import Any

from sixsentences_server.agent.search_query import formulate_search_query
from sixsentences_server.chat.discovery.constraints import (
    _paper_discovery_search_request,
    paper_discovery_constraints,
    paper_discovery_satisfying_works,
)
from sixsentences_server.chat.discovery.topics import (
    _NAMED_PAPER_COMPARISON,
    _paper_discovery_topic,
    _paper_discovery_topic_tokens,
    explicit_paper_discovery_request,
)
from sixsentences_server.chat.intents import (
    _BROAD_WEB_RESEARCH,
    _DEEP_RESEARCH_ASK,
    _EXPLICIT_WEB_RESEARCH,
)
from sixsentences_server.chat.limits import RESEARCH_SEARCH_MAX, RESEARCH_SEARCH_MIN
from sixsentences_server.chat.types import ToolStep
from sixsentences_server.core.models import WorkRecord
from sixsentences_server.llm.pool import LLMPool


def _multi_paper_followup_query(
    question: str,
    previous_queries: list[str],
    pool: LLMPool,
) -> str:
    """Formulate a distinct recovery angle for an undersatisfied paper set."""

    constraints = paper_discovery_constraints(question)
    pass_number = len(previous_queries) + 1
    contract = [f"Find distinct papers until {constraints.requested_count} qualify."]
    if constraints.minimum_year is not None:
        contract.append(f"Publication year must be {constraints.minimum_year} or later.")
    if constraints.primary_only:
        contract.append("Retrieve primary research, not reviews or surveys.")
    if constraints.foundational_only:
        contract.append(
            "Retrieve the originating method papers, not later benchmarks, "
            "applications, surveys or extensions."
        )
    if constraints.target_author is not None:
        contract.append(f"The requested author is {constraints.target_author}.")
    if constraints.target_year is not None:
        contract.append(f"The requested publication year is exactly {constraints.target_year}.")
    if constraints.foundational_only:
        contract.append(
            "Use a different scientific angle from the previous queries. "
            "Prioritise exact method names and the earliest papers that introduced them. "
            "Exclude later benchmarks, applications, surveys and extensions."
        )
    else:
        contract.append(
            "Use a different scientific angle from the previous queries. "
            + (
                "Prioritise benchmark, latency, memory and implementation evidence."
                if pass_number >= 3
                else "Expand method names and established technical synonyms."
            )
        )
    if previous_queries:
        contract.append("Previous queries: " + " | ".join(previous_queries[-2:]))
    candidate = formulate_search_query(
        _paper_discovery_search_request(question),
        pool,
        surface="academic",
        context="\n".join(contract),
    )
    normalized_previous = {" ".join(query.casefold().split()) for query in previous_queries}
    if candidate and " ".join(candidate.casefold().split()) not in normalized_previous:
        if constraints.foundational_only and _acronym_only_query(candidate):
            expanded = _expanded_previous_query(previous_queries)
            if expanded:
                acronym = re.sub(r"[^A-Za-z0-9+.#-]", "", candidate)
                return f'"{expanded}" AND "{acronym}"'[:240]
        return candidate
    topic = _paper_discovery_topic(question)
    year = f" AND {constraints.minimum_year}" if constraints.minimum_year is not None else ""
    if constraints.foundational_only:
        qualifier = " AND (introduced OR foundational OR original)"
    else:
        qualifier = (
            " AND (benchmark OR latency OR memory)"
            if pass_number >= 3
            else " AND (method OR evaluation OR implementation)"
        )
    return f'"{topic}"{qualifier}{year}'[:240]


def _expanded_previous_query(previous_queries: list[str]) -> str:
    """Return the newest meaningful multiword phrase from prior search passes."""

    return next(
        (
            phrase.strip()
            for query in reversed(previous_queries)
            for phrase in re.findall(r'"([^"\n]{8,})"', query)
            if len(phrase.split()) >= 2
        ),
        "",
    )


def _acronym_only_query(query: str) -> bool:
    """Detect an unsafe one-token acronym query such as bare ``RAG``."""

    tokens = re.findall(r"[A-Za-z0-9+.#-]+", query)
    return len(tokens) == 1 and tokens[0].isupper() and len(tokens[0]) <= 8


def _paper_discovery_next_decision(
    question: str,
    steps: list["ToolStep"],
    works: list[WorkRecord],
    pool: LLMPool,
    tools: dict[str, str],
    *,
    prior_steps: Sequence["ToolStep"] = (),
) -> dict[str, Any] | None:
    """Return the next deterministic discovery or reading step.

    Explicit paper requests must not depend on another routing-model call once
    the contract is known. This keeps recovery available when a provider is
    temporarily unavailable and makes an empty scholarly result trigger a
    genuinely different query instead of ending the turn.
    """

    if "find_papers" not in tools:
        return None
    constraints = paper_discovery_constraints(question)
    paper_search_steps = [step for step in steps if step.tool == "find_papers"]
    prior_paper_search_steps = [step for step in prior_steps if step.tool == "find_papers"]
    prior_paper_queries = [step.query for step in prior_paper_search_steps if step.query]
    prior_search_steps = [
        step for step in prior_steps if step.tool in {"find_papers", "web_search"}
    ]
    maximum_search_passes = RESEARCH_SEARCH_MAX
    searched_work_ids = {
        str(result.get("id") or "")
        for step in [*prior_paper_search_steps, *paper_search_steps]
        for result in step.results
        if isinstance(result, dict) and result.get("id")
    }
    searched_works = [work for work in works if work.id in searched_work_ids]
    web_recovery_steps = [
        step
        for step in steps
        if step.tool == "web_search" and "canonical primary paper" in step.reason
    ]
    # A canonical arXiv/DOI hit harvested from the web is appended to ``works``
    # but is not represented as an OpenAlex result id in the web card. Once the
    # bounded resolver ran, include those candidates in the completion gate.
    discovery_works = works if web_recovery_steps else searched_works
    satisfying_works = paper_discovery_satisfying_works(question, discovery_works)
    prior_searched_work_ids = {
        str(result.get("id") or "")
        for step in prior_paper_search_steps
        for result in step.results
        if isinstance(result, dict) and result.get("id")
    }
    prior_satisfying_works = [
        work for work in satisfying_works if work.id in prior_searched_work_ids
    ]
    reusable_prior_discovery = bool(
        not paper_search_steps and len(prior_satisfying_works) >= constraints.requested_count
    )

    if not paper_search_steps and not reusable_prior_discovery:
        initial_context = (
            "Resolve the canonical paper that originally introduced the named method. "
            "Prefer its exact title, authors and publication year. Exclude later surveys, "
            "benchmarks and applications."
            if constraints.foundational_only
            else ""
        )
        if prior_paper_queries:
            initial_context = "\n".join(
                part
                for part in (
                    initial_context,
                    "Use a distinct scholarly angle from these already observed queries: "
                    + " | ".join(prior_paper_queries[-3:]),
                )
                if part
            )
        formulated_query = formulate_search_query(
            _paper_discovery_search_request(question),
            pool,
            surface="academic",
            context=initial_context,
        )
        if constraints.target_author and constraints.target_year:
            acronyms = [
                original
                for original, normalized, acronym in _paper_discovery_topic_tokens(question)
                if acronym and normalized != constraints.target_author
            ]
            exact_parts = [
                f'"{constraints.target_author.title()}"',
                str(constraints.target_year),
            ]
            if acronyms:
                exact_parts.append(f'"{acronyms[0]}"')
            formulated_query = " AND ".join(exact_parts)
        normalized_prior_queries = {
            " ".join(query.casefold().split()) for query in prior_paper_queries
        }
        if " ".join(formulated_query.casefold().split()) in normalized_prior_queries:
            formulated_query = paper_discovery_followup_query(
                question,
                prior_paper_queries,
            )
        return {
            "action": "tool",
            "tool": "find_papers",
            "query": formulated_query,
            "_query_ready": True,
            "reason": "locating the papers requested by the user",
        }

    named_targets = [
        (original, normalized)
        for original, normalized, acronym in _paper_discovery_topic_tokens(question)
        if acronym
    ]
    quoted_named_target = bool(re.search(r'["“„][^"“„]{8,}["“”]', question))
    named_target = bool(named_targets) or quoted_named_target
    explicit_multi_target_comparison = bool(
        _NAMED_PAPER_COMPARISON.search(question) and len(named_targets) >= 2
    )
    exact_named_target_resolved = bool(
        constraints.target_author and constraints.target_year and satisfying_works
    )
    requested_required_passes = (
        (3 if constraints.requested_count > 1 else 2)
        if not exact_named_target_resolved
        and (
            constraints.requested_count > 1
            or constraints.minimum_year is not None
            or constraints.primary_only
            or constraints.foundational_only
            or constraints.read_sources
            or explicit_multi_target_comparison
        )
        else 1
    )
    # A research request is not allowed to terminate on one attractive search
    # page. Three distinct formulations are the minimum evidence check: exact
    # entities, the underlying scientific concept and an independent
    # benchmark/limitation angle. After that, evidence coverage decides whether
    # another pass is useful, up to the shared hard ceiling below.
    required_passes = (
        1 if reusable_prior_discovery else max(RESEARCH_SEARCH_MIN, requested_required_passes)
    )
    # A canonical web-resolution pass is an independent evidence lookup, not
    # a free-form browsing detour. Count it toward the three-pass research
    # floor so a verified arXiv/DOI recovery after two scholarly queries does
    # not trigger a redundant fourth lookup before opening the source.
    completed_discovery_passes = len(
        [*prior_search_steps, *paper_search_steps, *web_recovery_steps]
    )
    needs_required_pass = completed_discovery_passes < required_passes
    current_query_shapes = {
        " ".join(step.query.casefold().split()) for step in paper_search_steps if step.query
    }
    stalled_on_duplicate_observation = bool(
        len(paper_search_steps) >= required_passes
        and paper_search_steps
        and len(current_query_shapes) == 1
    )
    needs_recovery_pass = (
        len(paper_search_steps) < maximum_search_passes
        and not stalled_on_duplicate_observation
        and not web_recovery_steps
        and (
            not searched_works
            or (
                constraints.requested_count > 1
                and len(satisfying_works) < constraints.requested_count
            )
            or (
                (
                    constraints.minimum_year is not None
                    or constraints.primary_only
                    or constraints.foundational_only
                )
                and not satisfying_works
            )
            or (
                constraints.requested_count == 1
                and named_target
                and not explicit_multi_target_comparison
                and not paper_discovery_has_clear_match(question, searched_works)
            )
        )
    )
    if (
        constraints.foundational_only
        and len(paper_search_steps) >= 2
        and needs_recovery_pass
        and "web_search" in tools
    ):
        web_query = formulate_search_query(
            _paper_discovery_search_request(question),
            pool,
            surface="web",
            context=(
                "Resolve the exact canonical primary paper. Search by exact title, "
                "authors, year, DOI or arXiv id. Prefer arxiv.org or the publisher. "
                "Do not return a later benchmark, survey or application."
            ),
        )
        if _acronym_only_query(web_query):
            expanded = _expanded_previous_query([step.query for step in paper_search_steps])
            web_query = (
                f'"{expanded}" canonical primary paper arXiv'
                if expanded
                else paper_discovery_followup_query(
                    question,
                    [step.query for step in paper_search_steps],
                )
            )
        return {
            "action": "tool",
            "tool": "web_search",
            "query": web_query,
            "_query_ready": True,
            "reason": "resolving the canonical primary paper from an exact web source",
        }
    if needs_required_pass or needs_recovery_pass:
        previous_queries = [step.query for step in [*prior_paper_search_steps, *paper_search_steps]]
        recovery_query = (
            _multi_paper_followup_query(question, previous_queries, pool)
            if constraints.requested_count > 1
            or constraints.primary_only
            or constraints.foundational_only
            else paper_discovery_followup_query(question, previous_queries)
        )
        return {
            "action": "tool",
            "tool": "find_papers",
            "query": recovery_query,
            "_query_ready": True,
            "reason": (
                "checking the requested evidence set from a distinct scholarly angle"
                if needs_required_pass
                else "the earlier search did not satisfy the requested evidence set"
            ),
        }

    if constraints.read_sources and satisfying_works and "read_paper" in tools:
        read_ids = {step.query for step in steps if step.tool == "read_paper" and step.results}
        next_to_read = next(
            (
                work
                for work in satisfying_works[: constraints.requested_count]
                if work.id not in read_ids
            ),
            None,
        )
        if next_to_read is not None:
            return {
                "action": "tool",
                "tool": "read_paper",
                "work_id": next_to_read.id,
                "reason": "reading the requested primary source before comparing it",
            }
    return None


def _paper_discovery_routing_decision(
    question: str,
    steps: list["ToolStep"],
    works: list[WorkRecord],
    pool: LLMPool,
    tools: dict[str, str],
    *,
    prior_steps: Sequence["ToolStep"] = (),
) -> dict[str, Any] | None:
    """Apply the complete deterministic paper-discovery routing policy.

    This controller is shared by the AgentRunner slice and the remaining
    legacy specialist loop. It retains the existing mixed scholarly/web
    coverage rule instead of making Runner adoption silently academic-only.
    """

    decision = _paper_discovery_next_decision(
        question,
        steps,
        works,
        pool,
        tools,
        prior_steps=prior_steps,
    )
    coverage_steps = [*prior_steps, *steps]
    mixed_research = bool(
        "web_search" in tools
        and (
            _EXPLICIT_WEB_RESEARCH.search(question)
            or _DEEP_RESEARCH_ASK.search(question)
            or (
                _BROAD_WEB_RESEARCH.search(question)
                and (
                    not explicit_paper_discovery_request(question)
                    or paper_discovery_constraints(question).requested_count > 1
                )
            )
        )
    )
    if (
        mixed_research
        and len([step for step in coverage_steps if step.tool == "find_papers"]) >= 2
        and not any(step.tool == "web_search" for step in coverage_steps)
        and (not decision or decision.get("tool") != "web_search")
    ):
        prior_queries = [
            step.query for step in coverage_steps if step.tool in {"find_papers", "web_search"}
        ]
        web_query = formulate_search_query(
            _paper_discovery_search_request(question),
            pool,
            surface="web",
            context=(
                "Complement the scholarly evidence with current primary web sources, "
                "technical benchmarks, implementation evidence and documented "
                "limitations. Do not repeat these earlier queries: "
                + " | ".join(prior_queries[-4:])
            ),
        )
        return {
            "action": "tool",
            "tool": "web_search",
            "query": web_query,
            "_query_ready": True,
            "reason": "complementing the literature with current technical evidence",
        }
    return decision


def paper_discovery_followup_query(
    question: str,
    previous_queries: list[str],
) -> str:
    """Build the next distinct scholarly query for an explicit paper request.

    Pass two prioritises the named system or method itself. If that still does
    not yield a clear title match, pass three combines the named entity with
    the strongest remaining concept. This is deterministic, fast and never
    sends conversational filler or the raw user message to the provider.
    """

    tokens = _paper_discovery_topic_tokens(question)
    named = [item for item in tokens if item[2] or item[0][:1].isupper()]
    long_names = [item for item in named if len(item[1]) >= 5 and not item[2]]
    acronyms = [item for item in named if item[2]]
    concepts = [item for item in tokens if item not in named]
    anchor = (long_names or acronyms or tokens)[:1]
    candidates: list[str] = []
    expanded_previous = _expanded_previous_query(previous_queries)
    if anchor:
        if anchor[0][2] and expanded_previous:
            candidates.append(f'"{expanded_previous}" AND "{anchor[0][0]}"')
        else:
            candidates.append(f'"{anchor[0][0]}"')
    secondary_pool = [item for item in [*acronyms, *long_names, *concepts] if item not in anchor]
    if anchor and secondary_pool:
        candidates.append(f'"{anchor[0][0]}" AND "{secondary_pool[0][0]}"')
    if len(tokens) >= 2:
        candidates.append(" AND ".join(f'"{item[0]}"' for item in tokens[:3]))
    if tokens:
        candidates.append(" ".join(item[0] for item in tokens[:4]))
    topic = _paper_discovery_topic(question)
    if topic and topic != "research":
        pass_angles = [
            f'"{topic}" research paper',
            f'"{topic}" empirical study',
            f'"{topic}" independent evaluation',
        ]
        # Choose a pass-shaped angle even when a connector returns stale
        # echoed query metadata. This keeps AgentRunner signatures distinct
        # and prevents a valid third coverage pass from becoming an endless
        # reuse of the second observation.
        normalized_history = {
            " ".join(query.casefold().split()) for query in previous_queries if query
        }
        if len(previous_queries) >= 2 and len(normalized_history) < len(previous_queries):
            candidates.insert(0, pass_angles[min(len(previous_queries) - 2, 2)])
        candidates.extend(pass_angles)
    else:
        candidates.append("research paper")

    normalized_previous = {" ".join(query.casefold().split()) for query in previous_queries}
    for candidate in candidates:
        if " ".join(candidate.casefold().split()) not in normalized_previous:
            return candidate[:300]
    return (candidates[-1] + f" angle {len(previous_queries) + 1}")[:300]


def paper_discovery_has_clear_match(question: str, works: list[WorkRecord]) -> bool:
    """Return whether a retrieved title clearly names the requested topic."""

    tokens = _paper_discovery_topic_tokens(question)
    if not tokens:
        return False
    strong_names = {
        normalized
        for original, normalized, acronym in tokens
        if (acronym and len(normalized) >= 3) or (len(normalized) >= 5 and original[:1].isupper())
    }
    topic_terms = {normalized for _, normalized, _ in tokens}
    explicit_title_hints = {
        match.group(1).casefold()
        for match in re.finditer(
            r"\b([a-z0-9äöüß-]{5,})\s+(?:paper|artikel|studie)\b",
            question,
            re.IGNORECASE,
        )
    }
    for work in works:
        title_terms = set(re.findall(r"[a-z0-9äöüß]+", work.title.casefold()))
        if strong_names & title_terms:
            return True
        # Beginners often remember one distinctive title word and call the
        # source "the attention paper" or "the terraform paper". That direct
        # title hint is enough; arbitrary prose words still cannot stop the
        # recovery search early.
        if explicit_title_hints & title_terms:
            return True
        if len(topic_terms & title_terms) >= 2:
            return True
        # Half-remembered paper requests often contain one recognisable title
        # word plus the method described in the abstract. Treat that as a clear
        # hit only when title and scientific context agree; a generic title
        # token by itself remains insufficient.
        abstract_terms = set(re.findall(r"[a-z0-9äöüß]+", str(work.abstract or "").casefold()))
        if topic_terms & title_terms and len(topic_terms & (title_terms | abstract_terms)) >= 2:
            return True
    return False
