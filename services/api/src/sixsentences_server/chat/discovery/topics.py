"""Topic and request parsing for paper discovery."""

import re

from sixsentences_server.chat.work_ids import _WORK_ID_TOKEN

_PAPER_DISCOVERY_TERM = (
    r"(?:papers?\w*|ppaer\w*|papre\w*|paer\w*|preprints?|articles?|artikel\w*|"
    r"stud(?:y|ies|ie|ien)\w*|prim(?:ä|ae)r(?:arbeit|quelle)\w*|"
    r"original(?:arbeit|quelle)\w*|forschungsarbeit\w*|"
    r"method(?:en)?arbeit\w*|research\s+(?:works?|sources?))"
)
_EXPLICIT_PAPER_DISCOVERY = re.compile(
    rf"\b(?:find|search|look\s+for|show|open|locate|exist(?:s|ed)?|is\s+there|are\s+there|"
    rf"suche?\w*|finde?\w*|recherchier\w*|zeig\w*|öffne?\w*|oeffne?\w*|"
    rf"existier\w*|gibt(?:'s|s)?|gab)\b"
    rf".{{0,160}}\b{_PAPER_DISCOVERY_TERM}\b|"
    rf"\b{_PAPER_DISCOVERY_TERM}\b.{{0,100}}"
    rf"\b(?:dazu|hierzu|darüber|darueber|about|on\s+this|zu\s+dem\s+thema)\b|"
    # Natural beginner phrasing often mentions a half-remembered paper first
    # and only asks to find/show the original later in the sentence.
    rf"\b{_PAPER_DISCOVERY_TERM}\b.{{0,180}}"
    rf"\b(?:finde?\w*|suche?\w*|recherchier\w*|zeig\w*|öffne?\w*|open|locate)\b",
    re.IGNORECASE,
)
_NAMED_PAPER_COMPARISON = re.compile(
    r"\b(?:compare|comparison|contrast|vergleich|vergleiche|gegenüberstell|"
    r"gegenueberstell)\w*\b",
    re.IGNORECASE,
)


_PAPER_DISCOVERY_STOPWORDS = {
    "an",
    "about",
    "auch",
    "bereich",
    "bitte",
    "could",
    "dazu",
    "darueber",
    "darüber",
    "danke",
    "das",
    "dem",
    "den",
    "der",
    "die",
    "du",
    "ein",
    "erstell",
    "erstellen",
    "explain",
    "find",
    "finden",
    "findest",
    "gibt",
    "gibts",
    "genau",
    "gehört",
    "gehoert",
    "glaub",
    "glaube",
    "vergleich",
    "vergleiche",
    "vergiss",
    "compare",
    "comparison",
    "contrast",
    "hab",
    "habe",
    "hierzu",
    "ich",
    "is",
    "ist",
    "ister",
    "internet",
    "look",
    "nicht",
    "nein",
    "noch",
    "ok",
    "okay",
    "nem",
    "einem",
    "eine",
    "einen",
    "ganz",
    "ohne",
    "online",
    "orginal",
    "original",
    "originale",
    "originalen",
    "originaler",
    "originales",
    "paper",
    "papers",
    "paer",
    "papre",
    "ppaer",
    "please",
    "prior",
    "topic",
    "context",
    "only",
    "current",
    "authoritative",
    "request",
    "preprint",
    "research",
    "arbeiten",
    "arbeit",
    "aktuell",
    "aktuelle",
    "aktuellen",
    "aktuellste",
    "belegt",
    "belegte",
    "drei",
    "erstelle",
    "table",
    "tabelle",
    "lese",
    "lies",
    "laufzeit",
    "primärarbeiten",
    "primaerarbeiten",
    "primärquellen",
    "primaerquellen",
    "speicherbedarf",
    "speicherwerte",
    "rechts",
    "stelle",
    "stellen",
    "wichtig",
    "wichtige",
    "wirklich",
    "mir",
    "mit",
    "nur",
    "auf",
    "deutsch",
    "englisch",
    "belegen",
    "belege",
    "öffne",
    "oeffne",
    "markier",
    "markiere",
    "markieren",
    "mach",
    "speicher",
    "nix",
    "schau",
    "zeig",
    "stopp",
    "stop",
    "sonem",
    "so'nem",
    "search",
    "study",
    "studie",
    "studien",
    "thema",
    "there",
    "thank",
    "thanks",
    "und",
    "von",
    "was",
    "relevant",
    "relevante",
    "relevantes",
    "relevanten",
    "wichtigsten",
    "weiter",
    "what",
    "where",
    "wie",
    "wo",
    "would",
}
_TOPIC_BOUNDARY = re.compile(
    r"\b(?:lies|lese|read|open|inspect|vergleich|vergleiche|compare|erstell|create|"
    r"zeig|zeige|show|markier|highlight|beleg|cite|nenn|report|list)\w*\b",
    re.IGNORECASE,
)


_PAPER_CONTEXT_ENVELOPE = re.compile(
    r"Prior topic context only:\s*(?P<prior>.{1,20000}?)"
    r"(?:\nCurrent authoritative request:\s*(?P<current>.*)|$)",
    re.IGNORECASE | re.DOTALL,
)


def _paper_discovery_request_parts(question: str) -> tuple[str, str]:
    """Split the internal follow-up envelope without exposing its labels.

    The envelope is useful for preserving the latest instruction, but its
    control labels are not scientific entities.  Every deterministic query
    path uses this parser before tokenisation so words such as ``Prior`` or
    ``Current`` can never become provider queries.
    """

    match = _PAPER_CONTEXT_ENVELOPE.search(question)
    if match is None:
        return "", question.strip()
    return match.group("prior").strip(), (match.group("current") or "").strip()


_EXPLICIT_TOPIC_PHRASE = re.compile(
    r"\b(?:about|on|zu|(?:ü|ue)ber|im\s+bereich)\s+(?P<topic>\S.*)$",
    re.IGNORECASE,
)
_REFERENTIAL_TOPIC_PHRASE = re.compile(
    r"^\s*(?:"
    r"(?:this|that|it|these|those|the\s+same)(?:\s+(?:topic|subject|area))?|"
    r"the\s+right|"
    r"(?:dies(?:e|er|es|em|en)?|dasselbe|dem(?:selben)?)(?:\s+(?:thema|bereich))?|"
    r"(?:(?:the|den|dem|die|das)\s+)?"
    r"(?:(?:most|wichtig\w*|wich\w*|relevant\w*)\s+)?"
    r"(?:things?|ding\w*|points?|punkt\w*|aspects?|aspekt\w*)"
    r")\b",
    re.IGNORECASE,
)


def _explicit_current_topic(question: str) -> str:
    """Return a genuinely named topic in the current utterance, if any.

    This rejects referential phrases such as ``zu den wichtigsten Dingen``
    while accepting explicit topic switches such as ``on Kubernetes`` or
    ``über AWS CDK``.
    """

    matches = list(_EXPLICIT_TOPIC_PHRASE.finditer(question))
    if not matches:
        return ""
    candidate = matches[-1].group("topic").strip()
    if boundary := _TOPIC_BOUNDARY.search(candidate):
        candidate = candidate[: boundary.start()].strip()
    candidate = re.split(r"[.!?;\n]", candidate, maxsplit=1)[0].strip(" ,:-")
    if not candidate or _REFERENTIAL_TOPIC_PHRASE.search(candidate):
        return ""
    tokens = [
        token.strip(".-:")
        for token in re.findall(
            r"[A-Za-zÄÖÜäöüß][A-Za-zÄÖÜäöüß0-9+.#:-]{1,}",
            candidate,
        )
        if token.casefold().strip(".-:") not in _PAPER_DISCOVERY_STOPWORDS
        and len(token.strip(".-:")) >= 3
    ]
    return " ".join(tokens[:8]).strip()


def _paper_discovery_topic(question: str) -> str:
    """Return the scientific topic, excluding requested output operations."""

    prior_context, current_request = _paper_discovery_request_parts(question)
    prior_context = prior_context.split("\nPrior retrieval refinement:", 1)[0]
    explicit_current_topic = _explicit_current_topic(current_request)
    question = explicit_current_topic or prior_context or current_request
    match = re.search(
        r"\b(?:about|on|zu|über|ueber|im\s+bereich)\s+(\S.*)$",
        question,
        re.IGNORECASE,
    )
    topic = match.group(1) if match else question
    if boundary := _TOPIC_BOUNDARY.search(topic):
        topic = topic[: boundary.start()]
    replacements = {
        # Frequent German misspellings should improve the scientific query,
        # not become a literal second search that drowns the right results.
        r"\bsozitehcn(?:isch\w*)?\b": "sociotechnical",
        r"\bsoziotechn(?:isch\w*)?\b": "sociotechnical",
        r"\bsociotechnical\w*\b": "sociotechnical",
        r"\bsysteme?\b": "systems",
        r"\beffizient\w*\b": "efficient",
        r"\bspeicher(?:bedarf|werte?)\w*\b": "memory",
        r"\blaufzeit\w*\b": "runtime",
    }
    for pattern, replacement in replacements.items():
        topic = re.sub(pattern, replacement, topic, flags=re.IGNORECASE)
    tokens = [
        original
        for original, normalized, _ in _paper_discovery_topic_tokens(topic)
        if normalized not in _PAPER_DISCOVERY_STOPWORDS and not normalized.isdigit()
    ]
    return " ".join(tokens[:8]).strip() or "research"


def _paper_discovery_has_concrete_topic(question: str) -> bool:
    """Whether deterministic completion gates have a real scientific anchor."""

    if any(acronym for _original, _normalized, acronym in _paper_discovery_topic_tokens(question)):
        return True
    topic = _paper_discovery_topic(question).casefold().strip()
    return topic not in {
        "",
        "research",
        "this",
        "that",
        "it",
        "these",
        "those",
        "dazu",
        "hierzu",
        "darüber",
        "darueber",
        "dies",
        "diese",
        "das",
    }


def explicit_paper_discovery_request(question: str) -> bool:
    """Recognise a request to locate a paper, including common typing errors."""

    if _EXPLICIT_PAPER_DISCOVERY.search(question):
        return True
    if not _NAMED_PAPER_COMPARISON.search(question):
        return False
    # A novice will often say "compare it with BERT and GPT 3" without the
    # word "paper". Those named works still require scholarly retrieval; an
    # answer from whatever happens to be in context would look fluent but be
    # ungrounded. Keep ordinary pronoun-only comparisons on the current corpus.
    return any(token[2] for token in _paper_discovery_topic_tokens(question))


def _paper_discovery_topic_tokens(question: str) -> list[tuple[str, str, bool]]:
    """Return distinctive topic tokens as ``(original, normalized, acronym)``.

    The exact user utterance never reaches a search provider. These tokens are
    used only to create bounded, visibly different recovery searches when a
    routing model stops before it has actually located the requested paper.
    """

    prior_context, current_request = _paper_discovery_request_parts(question)
    prior_context = prior_context.split("\nPrior retrieval refinement:", 1)[0]
    explicit_current_topic = _explicit_current_topic(current_request)
    # The prior text supplies the referenced topic. From an anaphoric current
    # request retain only explicit entities (authors, acronyms and quoted
    # names), not output instructions such as "table" or "highlight". This is
    # what prevents typos in those instructions from becoming search concepts.
    current_entities: list[str] = []
    if prior_context and not explicit_current_topic:
        current_entities.extend(
            match.group(1)
            for match in re.finditer(
                r"\b(?:by|von)\s+([A-Za-zÄÖÜäöüß][A-Za-zÄÖÜäöüß'’-]{2,})\b",
                current_request,
                re.IGNORECASE,
            )
        )
        current_entities.extend(
            token for token in re.findall(r"\b[A-ZÄÖÜ][A-ZÄÖÜ0-9+.#-]{2,}\b", current_request)
        )
        current_entities.extend(
            match.group(1) for match in re.finditer(r'["“„]([^"“”„]{3,80})["“”]', current_request)
        )
    semantic_request = explicit_current_topic or (
        "\n".join([prior_context, *current_entities]) if prior_context else current_request
    )
    tokens: list[tuple[str, str, bool]] = []
    seen: set[str] = set()
    for original in re.findall(
        r"[A-Za-zÄÖÜäöüß][A-Za-zÄÖÜäöüß0-9+.#:-]{1,}",
        semantic_request,
    ):
        # A known internal work id is already an exact target for comparison
        # and extraction tools. Treating ``W1`` or ``W555`` as a paper title
        # would replace that deterministic operation with a redundant search.
        if _WORK_ID_TOKEN.fullmatch(original):
            continue
        normalized = original.casefold().strip(".-:")
        if len(normalized) < 3 or normalized in _PAPER_DISCOVERY_STOPWORDS or normalized in seen:
            continue
        seen.add(normalized)
        acronym = original.isupper() or any(char.isupper() for char in original[1:])
        tokens.append((original.strip(".-:"), normalized, acronym))
    return tokens
