"""Supported product languages and model-facing response instructions."""

import re

SUPPORTED_LANGUAGES = frozenset({"en", "de"})

_CODE = re.compile(r"```.*?(?:```|\Z)|`[^`\n]*`", re.DOTALL)
_QUOTED_LINE = re.compile(r"(?m)^[ \t]*>.*$")
_QUOTES = '"“„«»”'
_QUOTED_SPAN = re.compile(r"[\"“„«»”][^\"“„«»”\n]{1,2000}[\"“”»«]")
_SENTENCE = re.compile(r"[^.!?\n]+")
_WORD = re.compile(r"[^\W\d_]+(?:['’][^\W\d_]+)?")

_GERMAN_WORDS_TEXT = """
    deutsch deutsche deutschen ich bitte mach mache öffne oeffne zeig zeige fass fasse
    erklär erkläre erklären erklaer erklaere erklaeren beschreibe beschreiben übersetze
    uebersetze übersetzen nur nicht für fuer anfänger zusammen danach vergiss suche finde
    welche welcher welches welchen welchem vergleich vergleiche vergleichen vergleichst
    vergleicht wurde wurden ohne warum wieso weshalb weswegen wer wen wem wessen wo wann
    wozu wofür wofuer womit wodurch woher wohin worum worauf woraus worin wovon woran wobei
    wonach worüber worueber inwiefern ist sind kann kannst können koennen könnte könntest
    gibt bedeutet bedeuten heißt heisst funktioniert funktionieren genau das dem ein eine
    einen einem einer eines und oder aber auch mit von zu zum zur im vom beim über ueber
    zwischen unterschied unterschiede mir mich wir uns sie diese dieser dieses diesen diesem
    kein keine keinen danke dass sich viel viele kostet dauert liegt macht machen haben habe
    hast bist etwas noch schon jetzt auf nach sollte sollen muss müssen darf wird werden
    nichts gerne sehr wirklich hilft helfen frage antwort antworte erzähl erzähle sag gut
    """
_GERMAN_WORDS = frozenset(_GERMAN_WORDS_TEXT.split())
_ENGLISH_WORDS_TEXT = """
    english please find show explain summarize summarise only afterwards forget search
    passages beginner compare were without what how why who whom whose where when which
    are does do did can could would should the for with and or there this that these those
    about between difference you your thanks thank it its they them their not but to from
    into has have be been being some any more most than then if because here tell give
    know mean work works use used using
    """
_ENGLISH_WORDS = frozenset(_ENGLISH_WORDS_TEXT.split())
_GERMAN_OPENERS_TEXT = """
    warum wieso weshalb weswegen wer wen wem wessen wo wann wozu wofür wofuer womit
    wodurch woher wohin worum worauf woraus worin wovon woran wobei wonach worüber worueber
    inwiefern welche welcher welches welchen welchem
    """
_GERMAN_OPENERS = frozenset(_GERMAN_OPENERS_TEXT.split())
_ENGLISH_OPENERS = frozenset(
    {"what", "why", "where", "when", "which", "how", "who", "whom", "whose"}
)


def _without_quoted_material(text: str) -> str:
    """Drop code, quotations and quoted passages a request may carry."""

    text = _QUOTED_LINE.sub(" ", _CODE.sub(" ", text)).strip()
    if text[:1] in _QUOTES:
        text = text[1:]
    return _QUOTED_SPAN.sub(" ", text)


def _instruction_part(text: str) -> str:
    """Return the instruction line, without material pasted after its colon."""

    cleaned = _without_quoted_material(text)
    first_line = next((line for line in cleaned.splitlines() if line.strip()), "")
    head, colon, tail = first_line.partition(":")
    return head if colon and tail.strip() else first_line


def _language_scores(text: str) -> tuple[int, int]:
    """Count words unique to German and to English in each sentence.

    The word lists hold only words that are not also common words of English,
    Dutch, Afrikaans or French; shared words such as "wie", "was", "der",
    "den", "des", "du", "es", "is", "of" and "my" are left out so a Dutch or
    French request cannot flip the answer. Acronyms such as WHO, MIT or ES are
    ignored. A question word that opens a sentence counts as strong evidence;
    "was" and "wie" open a German question only next to other German words,
    and "was" an English one only next to English words.
    """

    german = english = 0
    for sentence in _SENTENCE.findall(text):
        words = [
            word.casefold()
            for word in _WORD.findall(sentence)
            if len(word) == 1 or not word.isupper()
        ]
        if not words:
            continue
        de = sum(word in _GERMAN_WORDS for word in words)
        en = sum(word in _ENGLISH_WORDS for word in words)
        first = words[0]
        if first in _GERMAN_OPENERS or (first in {"was", "wie"} and de > en):
            de += 2
        elif first in _ENGLISH_OPENERS or (first == "was" and en > de):
            en += 2
        german += de
        english += en
    return german, english


def _decisive_language(text: str) -> str | None:
    """Return a language only when its unique words clearly dominate."""

    german, english = _language_scores(text)
    if german >= 2 and german > english:
        return "de"
    if english >= 2 and english > german:
        return "en"
    return None


def normalize_language(language: str | None) -> str:
    """Return a supported language code, defaulting safely to English."""
    return language if language in SUPPORTED_LANGUAGES else "en"


def infer_response_language(text: str, fallback: str | None = None) -> str:
    """Use the current request language without changing the saved UI locale.

    A saved English interface must not make a clearly German chat response
    switch to English. The instruction the user typed decides before any
    pasted text, quotation or code, and only words unique to one language
    count, so an English abstract, a code snippet, a Dutch or French request
    or an acronym cannot flip the answer. Requests without such evidence keep
    the saved preference, while direct language instructions always win.
    """

    folded = text.casefold()
    if re.search(r"\b(?:auf\s+deutsch|antworte\s+deutsch)\b", folded):
        return "de"
    if re.search(r"\b(?:in\s+english|answer\s+in\s+english)\b", folded):
        return "en"
    if re.search(
        r"\b(?:schau|schaue|such|suche)\b.{0,60}\b(?:im\s+internet|online|im\s+web)\b",
        folded,
    ):
        return "de"
    for candidate in (_instruction_part(text), _without_quoted_material(text)):
        if language := _decisive_language(candidate):
            return language
    return normalize_language(fallback)


def response_language_instruction(language: str | None) -> str:
    """Build the system-prompt rule for the user's saved output language."""
    if normalize_language(language) == "de":
        return (
            "\n\nRESPONSE LANGUAGE\n"
            "Write all user-facing prose in natural, professional German. "
            "Use conventional, idiomatic wording. Do not invent unusual collective "
            "nouns or translate English product language literally. Preserve "
            "source titles, citation keys, code, LaTeX commands and proper names in "
            "their original form. Do not use em dashes or en dashes as "
            "punctuation. Use commas, colons, parentheses or full stops instead. "
            "Preserve hyphens required by source titles, established compound "
            "terms, URLs, code, identifiers, quotations and LaTeX syntax."
        )
    return (
        "\n\nRESPONSE LANGUAGE\n"
        "Write all user-facing prose in natural, professional English. "
        "Use conventional, idiomatic wording and avoid awkward literal translations. "
        "Preserve "
        "source titles, citation keys, code, LaTeX commands and proper names in "
        "their original form. Do not use em dashes or en dashes as punctuation. "
        "Use commas, colons, parentheses or full stops instead. Preserve hyphens "
        "required by source titles, established compound terms, URLs, code, "
        "identifiers, quotations and LaTeX syntax."
    )
