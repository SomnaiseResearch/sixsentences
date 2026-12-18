"""Paper discovery constraints, search requests and request context."""

import re
from datetime import UTC, datetime

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from sixsentences_server.chat.discovery.topics import (
    _PAPER_DISCOVERY_TERM,
    _explicit_current_topic,
    _paper_discovery_has_concrete_topic,
    _paper_discovery_request_parts,
    _paper_discovery_topic,
    _paper_discovery_topic_tokens,
    explicit_paper_discovery_request,
)
from sixsentences_server.chat.intents import (
    _RESEARCH_CONTINUATION,
    _SUBSTANTIVE_RESEARCH_REFINEMENT,
    _WORKSPACE_CONTINUATION_CANCEL,
)
from sixsentences_server.chat.limits import HISTORY_USER_TURNS
from sixsentences_server.core.db import ChatMessageRow, Run
from sixsentences_server.core.evidence_type import (
    follow_on_or_evaluation_like,
    foundational_method_requested,
    primary_research_requested,
    secondary_source_like,
)
from sixsentences_server.core.models import ReviewProtocol, WorkRecord
from sixsentences_server.ranking.scorer import protocol_relevance

_PAPER_COUNT_WORDS = {
    "one": 1,
    "ein": 1,
    "eine": 1,
    "einen": 1,
    "two": 2,
    "zwei": 2,
    "three": 3,
    "drei": 3,
    "four": 4,
    "vier": 4,
    "five": 5,
    "fünf": 5,
    "fuenf": 5,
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
}
_SOURCE_READING_REQUEST = re.compile(
    r"\b(?:read|open|inspect|lies|lese|öffne|oeffne|prüf|pruef)\w*\b"
    r".{0,80}\b(?:primary|original|prim(?:ä|ae)r|paper|papers|studie|studien|quelle|quellen)\w*\b|"
    r"\b(?:primary|original|prim(?:ä|ae)r|paper|papers|studie|studien|quelle|quellen)\w*\b"
    r".{0,80}\b(?:read|open|inspect|lies|lese|öffne|oeffne|prüf|pruef)\w*\b",
    re.IGNORECASE,
)


class PaperDiscoveryConstraints(BaseModel):
    """Observable retrieval requirements stated in a novice's request."""

    requested_count: int = 1
    minimum_year: int | None = None
    primary_only: bool = False
    foundational_only: bool = False
    read_sources: bool = False
    target_author: str | None = None
    target_year: int | None = None


_VAGUE_MULTI_PAPER_REQUEST = re.compile(
    rf"\b(?:ein(?:e|en)?\s+)?(?:paar|mehrere|einige|verschiedene|some|several|multiple)\b"
    rf".{{0,48}}\b{_PAPER_DISCOVERY_TERM}\b|"
    rf"\b{_PAPER_DISCOVERY_TERM}\b.{{0,48}}"
    r"\b(?:paar|mehrere|einige|verschiedene|some|several|multiple)\b",
    re.IGNORECASE,
)


def paper_discovery_constraints(question: str) -> PaperDiscoveryConstraints:
    """Extract only explicit paper-count, year, type and reading constraints."""

    # Conversation-envelope labels are server control metadata, never user
    # constraints. In particular, ``Current authoritative request`` must not
    # synthesize a "recent papers" filter from the word ``Current``.
    prior_context, current_request = _paper_discovery_request_parts(question)
    constraint_request = (
        "\n".join(part for part in (prior_context, current_request) if part) or question
    )
    normalized = constraint_request.casefold()
    raw_count = r"\d{1,2}|" + "|".join(map(re.escape, _PAPER_COUNT_WORDS))
    count_patterns = (
        re.compile(
            rf"\b(?P<count>{raw_count})\b(?:\s+[\wäöüß-]+){{0,3}}\s+"
            rf"\b{_PAPER_DISCOVERY_TERM}\b",
            re.IGNORECASE,
        ),
        # Novices often put the amount after the object: "Paper, irgendwie
        # 10 Stück". That is the same retrieval contract as "10 Paper".
        re.compile(
            rf"\b{_PAPER_DISCOVERY_TERM}\b"
            rf"(?:(?:\s+|[,.;:-]\s*)[^\W\d_]+){{0,5}}"
            rf"(?:\s+|[,.;:-]\s*)"
            rf"\b(?P<count>{raw_count})\b(?:\s*(?:stück|stueck|results?|treffer))?",
            re.IGNORECASE,
        ),
    )

    def extract_counts(value: str) -> list[int]:
        extracted: list[int] = []
        for count_pattern in count_patterns:
            for match in count_pattern.finditer(value.casefold()):
                matched_count = match.group("count").casefold()
                count = (
                    int(matched_count)
                    if matched_count.isdigit()
                    else _PAPER_COUNT_WORDS[matched_count]
                )
                extracted.append(min(20, max(1, count)))
        return extracted

    prior_layers = [part.strip() for part in prior_context.split("\nPrior retrieval refinement:")]
    # Historical refinements are ordered old -> new. A later smaller requested
    # set must not be changed back to an earlier larger count on "search deeper".
    inherited_count_source = next(
        (
            part
            for part in reversed(prior_layers)
            if extract_counts(part) or _VAGUE_MULTI_PAPER_REQUEST.search(part)
        ),
        prior_context,
    )
    inherited_counts = extract_counts(inherited_count_source or constraint_request)
    current_counts = extract_counts(current_request) if current_request else []
    current_vague_count = bool(
        current_request and _VAGUE_MULTI_PAPER_REQUEST.search(current_request)
    )
    counts = current_counts if current_counts or current_vague_count else inherited_counts
    count_source = (
        current_request
        if current_counts or current_vague_count
        else inherited_count_source or constraint_request
    )

    current_normalized = current_request.casefold()
    current_year_boundary = bool(
        re.search(
            r"\b(?:ab|seit|since|from|after|nach)\s+20\d{2}\b|"
            r"\b(?:aktuell\w*|neu(?:e|en|er|es)?|recent|current|latest|newest)\b",
            current_normalized,
        )
    )
    inherited_year_source = next(
        (
            part.casefold()
            for part in reversed(prior_layers)
            if re.search(
                r"\b(?:ab|seit|since|from|after|nach)\s+20\d{2}\b|"
                r"\b(?:aktuell\w*|neu(?:e|en|er|es)?|recent|current|latest|newest)\b",
                part,
                re.IGNORECASE,
            )
        ),
        normalized,
    )
    year_normalized = current_normalized if current_year_boundary else inherited_year_source
    minimum_years = [
        int(match.group(1))
        for match in re.finditer(
            r"\b(?:ab|seit|since|from|after|nach)\s+(20\d{2})\b",
            year_normalized,
        )
    ]
    foundational_only = foundational_method_requested(constraint_request)
    author_match = re.search(
        r"\b(?:by|von)\s+([A-Za-zÄÖÜäöüß][A-Za-zÄÖÜäöüß'’-]{2,})\b",
        constraint_request,
        re.IGNORECASE,
    )
    exact_years = [int(value) for value in re.findall(r"\b(?:19|20)\d{2}\b", constraint_request)]
    recent_request = bool(
        re.search(
            r"\b(?:aktuell\w*|neu(?:e|en|er|es)?|recent|current|latest|newest)\b",
            year_normalized,
        )
    )
    recent_floor = datetime.now(UTC).year - 4 if recent_request else None
    inferred_count = 5 if _VAGUE_MULTI_PAPER_REQUEST.search(count_source) else 1
    return PaperDiscoveryConstraints(
        requested_count=max([*counts, inferred_count]),
        minimum_year=max(minimum_years, default=recent_floor),
        primary_only=primary_research_requested(constraint_request),
        foundational_only=foundational_only,
        read_sources=bool(_SOURCE_READING_REQUEST.search(constraint_request)),
        target_author=author_match.group(1).casefold() if author_match else None,
        target_year=max(exact_years, default=None) if foundational_only else None,
    )


def _paper_discovery_search_request(question: str) -> str:
    """Build a marker-free semantic request for external query formulation."""

    topic = _paper_discovery_topic(question)
    constraints = paper_discovery_constraints(question)
    count = constraints.requested_count
    parts = [
        (
            f"Find {count} relevant research papers about {topic}"
            if count != 1
            else f"Find one relevant research paper about {topic}"
        )
    ]
    if constraints.minimum_year is not None:
        parts.append(f"published in or after {constraints.minimum_year}")
    if constraints.primary_only:
        parts.append("primary research only")
    if constraints.foundational_only:
        parts.append("the original foundational method paper")
    if constraints.target_author:
        parts.append(f"by {constraints.target_author}")
    if constraints.target_year is not None:
        parts.append(f"published in {constraints.target_year}")
    return ". ".join(parts) + "."


def paper_discovery_satisfying_works(
    question: str,
    works: list[WorkRecord],
) -> list[WorkRecord]:
    """Return distinct, relevant works satisfying explicit retrieval limits.

    This is deliberately a completion gate, not a silent result filter. A
    strict gate may trigger one more search, while the final answer can still
    explain which near-matches were found and why they did not qualify.
    """

    constraints = paper_discovery_constraints(question)
    topic = _paper_discovery_topic(question)
    protocol = ReviewProtocol(question=topic, query_string=topic)
    topic_terms = {
        token for token in re.findall(r"[a-z0-9äöüß]+", topic.casefold()) if len(token) >= 4
    }
    qualified: list[WorkRecord] = []
    seen_titles: set[str] = set()
    for work in works:
        if constraints.minimum_year is not None and (
            work.year is None or work.year < constraints.minimum_year
        ):
            continue
        if constraints.primary_only and secondary_source_like(work):
            continue
        if constraints.foundational_only and follow_on_or_evaluation_like(work):
            continue
        if constraints.target_year is not None and work.year != constraints.target_year:
            continue
        if constraints.target_author is not None and not any(
            constraints.target_author in author.casefold() for author in work.authors
        ):
            continue
        normalized_title = " ".join(re.findall(r"[a-z0-9]+", work.title.casefold()))
        if not normalized_title or normalized_title in seen_titles:
            continue
        work_text = f"{work.title} {work.abstract or ''} {' '.join(work.authors)}".casefold()
        matched_topic_terms = {term for term in topic_terms if term in work_text}
        required_matches = min(2, len(topic_terms))
        exact_named_match = bool(
            constraints.target_author
            and constraints.target_year
            and constraints.target_author in work_text
            and work.year == constraints.target_year
        )
        if not exact_named_match and (
            protocol_relevance(work, protocol) <= 0 or len(matched_topic_terms) < required_matches
        ):
            continue
        seen_titles.add(normalized_title)
        qualified.append(work)
    return qualified


_ANAPHORIC_PAPER_REFINEMENT = re.compile(
    rf"\b(?:mehr|weitere?|ander(?:e|en)?|more|further|additional|another)\b"
    rf".{{0,36}}\b{_PAPER_DISCOVERY_TERM}\b|"
    rf"\b(?:dazu|hierzu|darüber|darueber|on\s+this|about\s+that)\b"
    rf".{{0,120}}\b{_PAPER_DISCOVERY_TERM}\b|"
    rf"\b{_PAPER_DISCOVERY_TERM}\b.{{0,36}}"
    r"\b(?:mehr|weitere?|dazu|hierzu|darüber|darueber|more|further|additional)\b",
    re.IGNORECASE,
)
_REFERENTIAL_RESEARCH_FOLLOWUP = re.compile(
    r"\b(?:"
    r"noch\s+zu\s+(?:den|dem)\s+\w{3,28}\s+(?:ding|punkt|aspekt|thema)\w*|"
    r"(?:the|die|den|das)\s+(?:most\s+)?(?:important|relevant|wichtig)\w*\s+"
    r"(?:thing|point|aspect|ding|punkt|aspekt)\w*|"
    r"(?:on|about)\s+(?:(?:this|that|it|these|those|the\s+same)"
    r"(?:\s+(?:topic|subject))?|the\s+right)|"
    r"(?:zu|(?:ü|ue)ber)\s+(?:dies(?:e|er|es|em|en)?|dasselbe|dem(?:selben)?)"
    r"(?:\s+thema)?|"
    r"based\s+on\s+(?:that|this)|auf\s+basis\s+davon"
    r")\b",
    re.IGNORECASE,
)


def _paper_discovery_request_context(
    session: Session,
    run_id: int,
    question: str,
) -> str:
    """Carry the paper topic into a terse follow-up constraint.

    A novice often starts with ``what is Terraform?`` and then says only
    ``make a table about that and show me a relevant paper``. The latter is not
    a new topic and must not be sent to retrieval in isolation. We merge at
    most the latest substantive user topic, while the current wording remains
    last and therefore authoritative. Requests that name a new topic stay
    untouched.
    """

    explicit_current = explicit_paper_discovery_request(question)
    correction = bool(_WORKSPACE_CONTINUATION_CANCEL.search(question))
    continuation = bool(_RESEARCH_CONTINUATION.search(question))
    anaphoric_current = bool(
        _ANAPHORIC_PAPER_REFINEMENT.search(question)
        or _REFERENTIAL_RESEARCH_FOLLOWUP.search(question)
    )
    # A named topic in the current utterance always wins, even if the same
    # sentence also contains a continuation word such as "another" or
    # "dazu". This prevents Terraform context from hijacking a deliberate
    # switch to Kubernetes or AWS CDK.
    if _explicit_current_topic(question):
        return question
    if explicit_current and not correction and not anaphoric_current:
        return question
    if (
        not explicit_current
        and not _SUBSTANTIVE_RESEARCH_REFINEMENT.search(question)
        and not continuation
    ):
        return question
    previous_questions = session.scalars(
        select(ChatMessageRow.content)
        .where(ChatMessageRow.run_id == run_id, ChatMessageRow.role == "user")
        .order_by(ChatMessageRow.id.desc())
        .limit(HISTORY_USER_TURNS)
    ).all()
    prior_questions = [
        candidate for candidate in previous_questions if candidate.strip() != question.strip()
    ]
    previous: str | None = None
    refinements: list[str] = []
    for candidate in prior_questions:
        named_topic = _explicit_current_topic(candidate)
        concrete_topic = _paper_discovery_has_concrete_topic(candidate) and any(
            normalized
            not in {
                "since",
                "from",
                "after",
                "before",
                "year",
                "years",
                "jahr",
                "jahren",
                "seit",
                "ab",
                "recent",
                "latest",
                "newest",
                "aktuell",
                "aktuelle",
                "actually",
                "make",
                "keep",
                *_PAPER_COUNT_WORDS,
            }
            for _original, normalized, _acronym in _paper_discovery_topic_tokens(candidate)
        )
        referential = bool(
            _ANAPHORIC_PAPER_REFINEMENT.search(candidate)
            or _REFERENTIAL_RESEARCH_FOLLOWUP.search(candidate)
            or _SUBSTANTIVE_RESEARCH_REFINEMENT.search(candidate)
            or _RESEARCH_CONTINUATION.search(candidate)
            or (
                not concrete_topic
                and re.search(rf"\b(?:{_PAPER_DISCOVERY_TERM}|20\d{{2}})\b", candidate, re.I)
            )
        )
        if named_topic or (
            not referential
            and concrete_topic
            and not re.fullmatch(
                r"\s*(?:yes|ja|good|great|done|fertig|danke|continue|weiter|ok(?:ay)?|thanks)[.!?\s]*",
                candidate,
                re.IGNORECASE,
            )
            and not re.search(
                r"^\s*(?:make|keep)\s+(?:it|that|this)\s+(?:shorter|longer|clearer|simpler)\b",
                candidate,
                re.IGNORECASE,
            )
        ):
            # The newest genuine subject wins even when it was a normal
            # question rather than a paper request. Never revive an older
            # Terraform search after the user switched to Kubernetes.
            previous = candidate
            break
        if (
            referential
            and len(refinements) < 6
            and (
                not _RESEARCH_CONTINUATION.search(candidate)
                or explicit_paper_discovery_request(candidate)
                or _SUBSTANTIVE_RESEARCH_REFINEMENT.search(candidate)
                or re.search(r"\d", candidate)
            )
        ):
            refinements.append(candidate)
    if previous is None and (
        correction or anaphoric_current or not _paper_discovery_has_concrete_topic(question)
    ):
        run = session.get(Run, run_id)
        if run is not None and run.question.strip() != question.strip():
            previous = run.question
    if previous is None:
        return question
    for refinement in reversed(refinements):
        previous += f"\nPrior retrieval refinement: {refinement}"
    return f"Prior topic context only: {previous}\nCurrent authoritative request: {question}"
