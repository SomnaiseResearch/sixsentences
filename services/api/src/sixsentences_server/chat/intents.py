"""Deterministic patterns that recognise what a chat request asks for."""

import re

from sixsentences_server.agent.actions import analytical_chart_kind
from sixsentences_server.chat.knowledge import CAPABILITY_ASK
from sixsentences_server.chat.work_ids import _URL_IN_MESSAGE

# deterministic tool triggers: an explicit user request must not depend on a
# routing model's mood
_CLARIFY_ASK = re.compile(r"\b(clarif|klärung|kläre|rückfrag|nachfrag|ask me)", re.IGNORECASE)
# an explicit citation-format wish always yields the citation card
_CITE_FORMAT = re.compile(r"\b(bibtex|biblatex|ris|zotero|endnote|citavi|latex)\b", re.IGNORECASE)
# "what can you do" is a product question: answered from the self-knowledge
# section, never routed into a literature or web search
_CAPABILITY_ASK = CAPABILITY_ASK
# an explicit wish to see the PDF / highlighted passages opens the reader
# (mar?kier tolerates the common "makier" typo; mark(s|ed|ing) avoids "market")
_SHOW_PAPER_ASK = re.compile(
    r"\b(pdf|volltext|full.?text)\b|\bmark(s|ed|ing)?\b"
    r"|\b(highlight|mar?kier|annotat|hervorheb|unterstreich|anstreich)\w*",
    re.IGNORECASE,
)
_CONTEXTUAL_SHOW_PAPER_ASK = re.compile(
    r"\b(?:lad\w*|download\w*|open\w*|öffne?\w*|oeffne?\w*|"
    r"zeig\w*|show\w*|display\w*|view\w*)\b.{0,50}"
    r"\b(?:(?:das|dies(?:es|en)?|jenes|the|this|that)\s+)?"
    r"(?:paper|pdf|dokument|document|article|artikel)\w*\b|"
    r"\b(?:paper|pdf|dokument|document|article|artikel)\w*\b.{0,50}"
    r"\b(?:lad\w*|download\w*|open\w*|öffne?\w*|oeffne?\w*|"
    r"zeig\w*|show\w*|display\w*|view\w*)\b|"
    r"\b(?:lad|öffne|oeffne|zeig|show|open)\w*\s+(?:es|it|that|this)\b",
    re.IGNORECASE,
)
_CONTEXTUAL_SELECTION_FOLLOWUP = re.compile(
    r"^\s*(?:"
    r"(?:was\s+(?:ist|bedeutet)\s+(?:damit|das|dies)\b)|"
    r"(?:(?:kannst\s+du\s+)?(?:das|dies|diese\s+stelle)\s+)?"
    r"(?:erklär|erklaer|erläuter|erlaeuter|ordne|fass)\w*\b|"
    r"(?:warum|wieso)\s+(?:ist\s+)?(?:das|dies)\s+(?:wichtig|relevant)\b|"
    r"(?:what\s+does\s+(?:this|that|it)\s+mean\b)|"
    r"(?:explain|elaborate\s+on|interpret|summari[sz]e)\s+(?:this|that|it|the\s+passage)\b|"
    r"(?:why\s+is\s+(?:this|that|it)\s+(?:important|relevant)\b)"
    r")",
    re.IGNORECASE,
)
_PAPER_OVERVIEW_ASK = re.compile(
    r"\b(?:overview|landscape|map|state\s+of\s+(?:the\s+)?(?:research|evidence)|"
    r"überblick|ueberblick|forschungsstand|evidenzlage|landkarte)\b"
    r".{0,100}\b(?:papers?|stud(?:y|ies)|literature|research|paper|studien|"
    r"literatur|forschung)\b|"
    r"\b(?:papers?|stud(?:y|ies)|literature|paper|studien|literatur)\b"
    r".{0,100}\b(?:overview|landscape|map|überblick|ueberblick|"
    r"forschungsstand|evidenzlage)\b",
    re.IGNORECASE,
)


_SAVE_PAPER_ASK = re.compile(
    r"(?=.*\b(?:save|saved|add|keep|store|retain|speicher\w*|ableg\w*|"
    r"behalt\w*|füg\w*|hinzufüg\w*)\b)"
    r"(?=.*\b(?:library|libary|bibliothek|biblothek|sammlung|"
    r"papers?|pdf|document|dokument|source|quelle|study|studie|"
    r"this|that|it|dies(?:es|en|e)?|das)\b)",
    re.IGNORECASE,
)
_NO_NEW_RESEARCH = re.compile(
    r"\b(?:"
    r"(?:do\s+not|don['’]?t|without|no)\s+(?:(?:new|another|further|more)\s*)?"
    r"(?:(?:web|internet|online)\s+)?(?:search(?:ing)?|research|lookup|brows\w*|googl\w*|"
    r"look(?:ing)?(?:\s+(?:it|this|that))?\s+(?:up|online)|"
    r"(?:check|consult|read)\s+(?:the\s+)?(?:web|internet|online|official))|"
    r"nothing\s+(?:new|else)\s+to\s+(?:search|look\s+up)|"
    r"(?:nichts|nix|nichts\s+mehr|nicht|keine)\s+"
    r"(?:(?:neu\w{0,20}|weiter\w{0,20}|nochmal|erneut)\s*)?"
    r"(?:(?:im\s+(?:internet|web|netz)|online)\s+)?"
    r"(?:such\w*|recherch\w*|nachschlag\w*|(?:web|internet)(?:suche|recherche)|googel\w*)|"
    r"ohne\s+(?:(?:neue|weitere|erneute)\s+)?"
    r"(?:suche|recherche|(?:web|internet)(?:suche|recherche))|"
    r"ohne\s+(?:(?:erneut|nochmal|weiter)\s+)?zu\s+"
    r"(?:such\w*|recherchier\w*|nachschlag\w*)|"
    r"(?:such\w*|recherchier\w*|schau\w*)\s+(?:bitte\s+)?nicht\s+"
    r"(?:(?:im|in\s+the)\s+)?(?:internet|web|netz|online)|"
    r"(?:nur|only)\s+(?:das|dieses|the|this|current|open|offene|vorhandene)\s+"
    r"(?:paper|papier|document|dokument|material|materialien)\s+(?:nutzen|verwenden|use)"
    r")\b",
    re.IGNORECASE,
)
_SUBSTANTIVE_RESEARCH_REFINEMENT = re.compile(
    r"(?=.*\b(?:ne|no|actually|doch|correction|korrektur|focus|fokus|"
    r"restrict|beschränk|limit|nur|only)\w*\b)"
    r"(?=.*\b(?:peer[ -]?review\w*|title(?:\s*(?:and|&|und)\s*abstract)?|"
    r"titel(?:\s*(?:und|&)\s*abstract)?|abstract|full[ -]?text|volltext|"
    r"method\w*|methode\w*|population|sample|stichprobe|outcome|ergebnis|"
    r"year|jahr|country|land|language|sprache)\w*\b)",
    re.IGNORECASE,
)
_RESEARCH_CONTINUATION = re.compile(
    r"\b(?:"
    r"(?:such|recherchier|schau)\w*.{0,32}(?:tiefer|weiter|nochmal|erneut|mehr)|"
    r"(?:tiefer|weiter|nochmal|erneut)\w*.{0,32}(?:such|recherchier)\w*|"
    r"(?:scholar|wissenschaftlich\w*)[ -]?(?:such|recherch)\w*|"
    r"(?:search|research)\w*.{0,32}(?:deeper|further|again|more)|"
    r"(?:deeper|further|again)\w*.{0,32}(?:search|research)\w*"
    r")\b",
    re.IGNORECASE,
)
_LIBRARY_INVENTORY_LOCATION = re.compile(
    r"\b(?:library|libary|bibliothek|biblothek|papersammlung|quellensammlung)\w*\b",
    re.IGNORECASE,
)
_LIBRARY_INVENTORY_PAPER = re.compile(
    r"\b(?:papers?|pdfs?|articles?|documents?|sources?|stud(?:y|ies)|"
    r"artikel|dokumente?|quellen?|studie[n]?)\b",
    re.IGNORECASE,
)
_LIBRARY_INVENTORY_VERB = re.compile(
    r"\b(?:what|which|list|search|find|filter|show|have|has|contain|available|"
    r"how\s+many|was|welch|list|such|find|filter|zeig|gibt|hab|hba|enthält|"
    r"enthaelt|vorhanden)\w*\b",
    re.IGNORECASE,
)
_LIBRARY_DIRECT_OPEN = re.compile(
    r"\b(?:open|read|display|show|zeig|öffn|oeffn|lies|les|anzeig)\w*\b",
    re.IGNORECASE,
)
_LIBRARY_SINGLE_SELECTOR = re.compile(
    r"\b(?:a|an|one|any|some|ein(?:e[snm]?)?|irgendein\w*|"
    r"egal\s+welch\w*)\b",
    re.IGNORECASE,
)


def _library_inventory_request(question: str) -> bool:
    """Return whether the user asks about papers stored in their own Library."""

    return bool(
        _LIBRARY_INVENTORY_LOCATION.search(question)
        and _LIBRARY_INVENTORY_PAPER.search(question)
        and _LIBRARY_INVENTORY_VERB.search(question)
        and not _SAVE_PAPER_ASK.search(question)
        and not (
            _LIBRARY_DIRECT_OPEN.search(question) and _LIBRARY_SINGLE_SELECTOR.search(question)
        )
    )


_VERIFY_CLAIM_ASK = re.compile(
    r"\b(verify|fact.?check|check|prüf|verifizier|beleg)\w*\b.{0,28}"
    r"\b(claim|aussage|behauptung|these|fakt)\w*\b"
    r"|\b(stimmt|is it true|belegt)\b",
    re.IGNORECASE,
)


def _claim_text_for_verification(question: str) -> str:
    """Extract an explicitly quoted claim from a compound user request."""

    match = re.search(
        r"\b(?:claim|aussage|behauptung|these)\w{0,20}\s*(?:[:\-]\s*)?"
        r"[\"„“']([^\"„“']{8,800})[\"„“']",
        question,
        re.IGNORECASE,
    )
    return match.group(1).strip() if match else question.strip()


_WEB_RESEARCH_ACTION = (
    r"\b(?:search(?:ing)?|research(?:ing)?|look(?:ing)?|check(?:ing)?|verify|consult|"
    r"read|find|finding|finde|such\w*|recherchier\w*|schau\w*|prüf\w*|ueberpruef\w*|"
    r"überprüf\w*|kontrollier\w*|lies|nachschlag\w*)\b"
)
_WEB_RESEARCH_TARGET = (
    r"\b(?:internet|web|online|netz|official|offiziell\w*|documentation|docs?|"
    r"dokumentation|website|webseite|vendor|hersteller)\b"
)
_EXPLICIT_WEB_RESEARCH = re.compile(
    _WEB_RESEARCH_ACTION
    + r"[^.!?;\n]{0,100}"
    + _WEB_RESEARCH_TARGET
    + r"|(?:^|[.!?;\n])\s*(?:(?:kannst|könntest|koenntest)\s+du\s+)?"
    r"(?:bitte\s+)?(?:im\s+)?"
    + _WEB_RESEARCH_TARGET
    + r"[^.!?;\n]{0,60}\b(?:such\w*|recherchier\w*|nachschlag\w*)\b"
    + r"|(?:^|[.!?;\n])\s*(?:please\s+|bitte\s+)?"
    r"(?:(?:web|online|internet)\s+(?:search|research)|websuche|internetrecherche|"
    r"googel\w*|google|browse)\b",
    re.IGNORECASE,
)


def _explicit_web_research_request(question: str) -> bool:
    """Require a discovery action, not an incidental web-related noun."""

    return bool(
        _EXPLICIT_WEB_RESEARCH.search(question)
        and not _URL_IN_MESSAGE.search(question)
        and not _NO_NEW_RESEARCH.search(question)
    )


def explicit_web_research_request(question: str) -> bool:
    """Public request-boundary helper for explicit Sonar discovery intent.

    Exact URLs intentionally return ``False``: opening a user-supplied page is
    handled by the separately constrained webpage reader and must not grant a
    general web-search capability to the turn.
    """

    return _explicit_web_research_request(question)


_BROAD_WEB_RESEARCH = re.compile(
    r"\b(?:benchmark\w*|vergleich\w*|compare\w*|current|aktuell\w*|overview|"
    r"überblick|ueberblick|landscape|paper\w*|stud(?:y|ies|ie|ien)\w*)\b",
    re.IGNORECASE,
)
_DEEP_RESEARCH_ASK = re.compile(
    r"\b(?:gründlich\w*|ausführlich\w*|umfassend\w*|tiefgehend\w*|"
    r"detailliert\w*|tiefer\w*|vertief\w*|deep(?:er)?|deep[- ]?dive|"
    r"in[- ]depth|thorough(?:ly)?|"
    r"comprehensive|exhaustive(?:ly)?)\b",
    re.IGNORECASE,
)
_MUTATION_VERB = re.compile(
    r"\b(?:add|append|insert|edit|change|update|replace|rename|remove|delete|"
    r"set|correct|fix|ergänz\w*|hinzufüg\w*|füg\w*|bearbeit\w*|änder\w*|"
    r"ersetz\w*|umbenenn\w*|entfern\w*|lösch\w*|korrigier\w*)\b",
    re.IGNORECASE,
)
_DELETE_VERB = re.compile(
    r"\b(?:remove|delete|drop|entfern\w*|lösch\w*|rausnehm\w*)\b",
    re.IGNORECASE,
)
_TABLE_OBJECT = re.compile(
    r"\b(?:table|tabell\w*|tbaell\w*|row|rows|column|columns|cell|cells|"
    r"zeile\w*|spalte\w*|zelle\w*|eintr(?:ag|äge|aege)\w*)\b",
    re.IGNORECASE,
)
_TABLE_CREATE_VERB = re.compile(
    r"\b(?:create|make|build|prepare|show|render|give|"
    r"erstell\w*|mach\w*|bau\w*|zeig\w*|gib\w*)\b",
    re.IGNORECASE,
)
_TABLE_READ_QUESTION = re.compile(
    r"\b(?:what|was|which|welche\w*|wie)\b.{0,80}"
    r"\b(?:table|tabell\w*)\b|"
    r"\b(?:table|tabell\w*)\b.{0,80}"
    r"\b(?:show|contain|say|summari[sz]e|zeigt|enthält|enthaelt|steht|sagt|"
    r"fass\w*|zusammenfass\w*|über|ueber|about)\b",
    re.IGNORECASE,
)
_COMMENT_OBJECT = re.compile(
    r"\b(?:pdf|paper|comment|comments|annotation|annotations|note|notes|"
    r"kommentar\w*|anmerkung\w*|notiz\w*|markierung\w*|highlight\w*)\b",
    re.IGNORECASE,
)


def _explicit_table_mutation(question: str) -> bool:
    return bool(_MUTATION_VERB.search(question) and _TABLE_OBJECT.search(question))


def _new_evidence_table_requested(question: str) -> bool:
    """Whether this turn explicitly asks for a new grounded table artifact."""

    return bool(_TABLE_CREATE_VERB.search(question) and _TABLE_OBJECT.search(question))


def _existing_table_read_requested(question: str) -> bool:
    """Whether the user asks about a table already visible in the thread."""

    return bool(_TABLE_READ_QUESTION.search(question))


def _explicit_annotation_mutation(question: str) -> bool:
    return bool(_MUTATION_VERB.search(question) and _COMMENT_OBJECT.search(question))


def _chart_kind_for(question: str) -> str | None:
    """Resolve only chart dimensions the user's wording actually supports."""
    return analytical_chart_kind(question)


def _chart_scope_for(question: str) -> str:
    normalized = question.casefold()
    if re.search(r"\b(?:included|include|eingeschlossen\w*|inkludiert\w*)\b", normalized):
        return "included"
    if re.search(r"\b(?:excluded|exclude|ausgeschlossen\w*)\b", normalized):
        return "excluded"
    if re.search(r"\b(?:unsure|uncertain|unklar\w*|unsicher\w*)\b", normalized):
        return "unsure"
    return "all"


_WORKSPACE_CONTINUATION_CANCEL = re.compile(
    r"\b(?:cancel|nevermind|never\s+mind|do\s+not|don't|stop|wait|"
    r"abbrechen|abbruch|doch\s+nicht|nicht\s+mehr|lass(?:en)?\s+wir|stopp|"
    r"nee?|nee\s+halt|ne\s+halt|halt\s+mal|warte)\b",
    re.IGNORECASE,
)
