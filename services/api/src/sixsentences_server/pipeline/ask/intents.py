"""Deterministic readings of what an ask-mode question asks for."""

import re

# with an attached document the question is about THAT document: the live web
# only joins in when the user actually asks for it
_WEB_WISH = re.compile(
    r"\b(web|internet|online|news|aktuell\w*|current|latest|recent|neuest\w*)\b",
    re.IGNORECASE,
)
_EXPLICIT_WEB_WISH = re.compile(
    r"\b(web|internet|online|website|webseite|netz|homepage|url)\b",
    re.IGNORECASE,
)
_OFFICIAL_SOURCE_WISH = re.compile(
    r"\b(?:official|officially|offiziell\w*|hersteller(?:dokumentation)?|"
    r"vendor\s+(?:docs?|documentation)|primary\s+documentation|"
    r"original\s+documentation)\b",
    re.IGNORECASE,
)
# A citation card is only useful when the user asks for a formatted reference.
# Words such as "source" and "Quelle" describe grounding just as often as a
# bibliography request, so they must not create an unrelated export card.
_CITE_WISH = re.compile(
    r"\b(cite|citation|zitier\w*|zitat|bibliograf\w*|"
    r"formatted reference|formatierte referenz)\b",
    re.IGNORECASE,
)
# "Give me the source for that" is a direct request for a reusable reference,
# while "use only available sources" is merely a grounding constraint. Keep
# the generic nouns out of _CITE_WISH and require an explicit request verb.
_SOURCE_CARD_WISH = re.compile(
    r"\b(?:gib|gebt|zeig|zeige|nenn|nenne|liefer|liefere|erstell|erstelle|"
    r"give|show|name|provide|create|prepare)\b"
    r"[\wäöüß'-]{0,24}(?:\s+[\wäöüß'-]{1,24}){0,4}\s+"
    r"(?:quelle|source|referenz|reference)\b",
    re.IGNORECASE,
)
_TABLE_WISH = re.compile(
    r"\b(table|comparison table|evidence table|tabelle|vergleichstabelle|"
    r"evidenztabelle|matrix)\w*\b|"
    r"\b(?:papers?|studien?)\b.{0,64}\b(?:übersichtlich|uebersichtlich)\w*"
    r".{0,32}\b(?:gegenüberstell|gegenueberstell|vergleich)\w*\b",
    re.IGNORECASE,
)
_COMPARE_WISH = re.compile(
    r"\b(compare|comparison|contrast|vergleich|vergleiche|gegenüberstell)\w*\b",
    re.IGNORECASE,
)
_PAPER_OVERVIEW_WISH = re.compile(
    r"\b(?:overview|landscape|map|state\s+of\s+(?:the\s+)?(?:research|evidence)|"
    r"überblick|ueberblick|forschungsstand|evidenzlage|landkarte)\b"
    r".{0,100}\b(?:papers?|stud(?:y|ies)|literature|research|paper|studien|"
    r"literatur|forschung)\b|"
    r"\b(?:papers?|stud(?:y|ies)|literature|paper|studien|literatur)\b"
    r".{0,100}\b(?:overview|landscape|map|überblick|ueberblick|"
    r"forschungsstand|evidenzlage)\b",
    re.IGNORECASE,
)
# with an attached document, the index top-up only joins in when the user
# wants surrounding literature — else off-topic hits pollute the answer
_LITERATURE_WISH = re.compile(
    r"\b(literatur\w*|literature|vergleich\w*|compare|comparison|related|"
    r"einordn\w*|weitere|andere|other|similar|ähnlich\w*|forschung\w*|research)\b",
    re.IGNORECASE,
)
_EXPLICIT_PAPER_SEARCH = re.compile(
    r"\b(?:search|find|look\s+for|suche?\w*|finde?\w*|recherchier\w*)\b"
    r".{0,100}\b(?:papers?|stud(?:y|ies)|literature|paper|studien|literatur)\b|"
    r"\b(?:papers?|stud(?:y|ies)|literature|paper|studien|literatur)\b"
    r".{0,100}\b(?:search|find|suche?\w*|finde?\w*|recherchier\w*)\b",
    re.IGNORECASE,
)
_URL_IN_QUESTION = re.compile(r"https?://[^\s<>]+", re.IGNORECASE)
