"""Deterministic checks of what a Writer request asks for."""

import re
from typing import Any

from sixsentences_server.agent.actions import workspace_actions_requested
from sixsentences_server.writer.selection import writer_selection_matching_quote

_LOCAL_EDIT_REQUEST = re.compile(
    r"\b(?:rewrite|rephrase|paraphras\w*|shorten|tighten|polish|clarify|"
    r"proofread|umschreib\w*|umformulier\w*|paraphrasier\w*|kürz\w*|"
    r"kuerz\w*|formulier\w*|überarbeit\w*|ueberarbeit\w*|korrigier\w*|"
    r"verbesser\w*)\b|\bschreib\w*(?:\s+\S+){0,5}\s+um\b",
    re.IGNORECASE,
)
_BROAD_WRITER_REQUEST = re.compile(
    r"\b(?:whole|entire|full|complete|all|every|multiple|several)\b.{0,48}"
    r"\b(?:manuscript|paper|document|project|section|chapter|file)s?\b"
    r"|\b(?:manuscript|paper|document|project)[-\s](?:wide|level)\b"
    r"|\b(?:across|throughout)\b.{0,32}"
    r"\b(?:manuscript|paper|document|project|section|file)s?\b"
    r"|\b(?:ganz\w*|gesamt\w*|vollständig\w*|alle\w*|mehrere\w*)\b.{0,48}"
    r"\b(?:manuskript|paper|dokument|projekt|abschnitt|kapitel|datei)\w*\b"
    r"|\b(?:projektweit\w*|manuskriptweit\w*|dokumentweit\w*|"
    r"überall|ueberall|durchgehend)\b",
    re.IGNORECASE,
)
_TEMPLATE_CLEANUP_REQUEST = re.compile(
    r"\b(?:remove|delete|strip|clear|replace|entfern\w*|lösch\w*|loesch\w*|"
    r"bereinig\w*|ersetz\w*)\b.{0,120}\b(?:boilerplate|bpilerplate|"
    r"template\s+(?:content|boilerplate)|skeleton|vorlageninhalt\w*|"
    r"(?:all|every|remaining|unneeded|unused|alle\w*|sämtlich\w*|saemtlich\w*|"
    r"unnötig\w*|unnoetig\w*)\s+(?:placeholder|platzhalter)\w*)\b"
    r"|\b(?:boilerplate|bpilerplate|template\s+(?:content|boilerplate)|skeleton|"
    r"vorlageninhalt\w*|(?:all|every|remaining|unneeded|unused|alle\w*|"
    r"sämtlich\w*|saemtlich\w*|unnötig\w*|unnoetig\w*)\s+"
    r"(?:placeholder|platzhalter)\w*)\b.{0,120}\b(?:remove|delete|strip|clear|"
    r"replace|entfern\w*|lösch\w*|loesch\w*|bereinig\w*|ersetz\w*)\b",
    re.IGNORECASE,
)
_STRICT_PLACEHOLDER_CLEANUP_REQUEST = re.compile(
    r"\b(?:all|every|remaining|unneeded|unused|alle\w*|sämtlich\w*|saemtlich\w*|"
    r"unnötig\w*|unnoetig\w*)\s+(?:placeholder|platzhalter)\w*\b",
    re.IGNORECASE,
)
_FULL_DOCUMENT_DRAFT_REQUEST = re.compile(
    r"\b(?:write|draft|create|prepare|make|rewrite|schreib\w*|erstell\w*|mach\w*|"
    r"formulier\w*|"
    r"verfass\w*|ersetz\w*)\b.{0,80}\b(?:complete|full|entire|komplett\w*|"
    r"vollständig\w*|ganz\w*)\b.{0,40}\b(?:report|paper|manuscript|document|"
    r"bericht|manuskript|dokument)\w*\b"
    r"|\b(?:complete|full|entire|komplett\w*|vollständig\w*|ganz\w*)\b.{0,40}"
    r"\b(?:report|paper|manuscript|document|bericht|manuskript|dokument)\w*\b"
    r".{0,80}\b(?:write|draft|create|prepare|make|rewrite|schreib\w*|erstell\w*|"
    r"mach\w*|formulier\w*|verfass\w*|ersetz\w*)\b",
    re.IGNORECASE,
)
_EXTERNAL_CONTEXT_REQUEST = re.compile(
    r"\b(?:cit(?:e|ation)\w*|reference\w*|source\w*|paper\w*|"
    r"literature\w*|evidence\w*|stud(?:y|ies)|dataset\w*|data|"
    r"interview\w*|survey\w*|figure\w*|visual\w*|graphic\w*|table\w*|"
    r"beleg\w*|zitier\w*|quelle\w*|paper\w*|literatur\w*|evidenz\w*|"
    r"studie\w*|daten\w*|interview\w*|umfrage\w*|grafik\w*|abbildung\w*|"
    r"tabelle\w*)\b",
    re.IGNORECASE,
)
_MANUSCRIPT_MUTATION_REQUEST = re.compile(
    r"\b(?:write|draft|create|prepare|make|insert|revise|rewrite|edit|replace|change|"
    r"update|shorten|"
    r"expand|delete|remove|"
    r"formulat\w*|"
    r"schreib\w*|formulier\w*|erstell\w*|mach\w*|ersetz\w*|"
    r"änder(?:e|n|st|t)\w*|aender(?:e|n|st|t)\w*|"
    r"aktualisier\w*|korrigieren?|füg\w*|fueg\w*|überarbeit\w*|ueberarbeit\w*|"
    r"umschreib\w*|kürz\w*|kuerz\w*|ergänz\w*|ergaenz\w*|lösch\w*|"
    r"loesch\w*|entfern\w*)\b",
    re.IGNORECASE,
)
_NEGATED_MANUSCRIPT_MUTATION = re.compile(
    r"\b(?:do\s+not|don['’]t|without|not\s+yet|nothing|nicht|nichts|noch\s+nicht|ohne)\b"
    r".{0,36}\b(?:write|draft|create|prepare|make|insert|revise|rewrite|edit|replace|"
    r"change|update|"
    r"shorten|expand|"
    r"delete|remove|"
    r"formulat\w*|schreib\w*|formulier\w*|erstell\w*|mach\w*|ersetz\w*|"
    r"änder(?:e|n|st|t)\w*|aender(?:e|n|st|t)\w*|aktualisier\w*|korrigieren?|"
    r"füg\w*|fueg\w*|überarbeit\w*|"
    r"ueberarbeit\w*|umschreib\w*|kürz\w*|kuerz\w*|ergänz\w*|ergaenz\w*|"
    r"lösch\w*|loesch\w*|entfern\w*)\b"
    r"|\b(?:write|draft|create|prepare|make|insert|revise|rewrite|edit|replace|change|"
    r"update|shorten|"
    r"expand|delete|remove|"
    r"formulat\w*|schreib\w*|formulier\w*|erstell\w*|mach\w*|ersetz\w*|"
    r"änder(?:e|n|st|t)\w*|aender(?:e|n|st|t)\w*|aktualisier\w*|korrigieren?|"
    r"füg\w*|fueg\w*|überarbeit\w*|"
    r"ueberarbeit\w*|umschreib\w*|kürz\w*|kuerz\w*|ergänz\w*|ergaenz\w*|"
    r"lösch\w*|loesch\w*|entfern\w*)\b"
    r".{0,24}\b(?:not|nothing|nicht|nichts|noch\s+nicht|noch\s+nichts)\b",
    re.IGNORECASE,
)
_MUTATION_ACTION_STEMS = (
    "write",
    "draft",
    "create",
    "prepare",
    "make",
    "insert",
    "revise",
    "rewrite",
    "edit",
    "replace",
    "change",
    "update",
    "shorten",
    "expand",
    "delete",
    "remove",
    "schreib",
    "formulier",
    "erstell",
    "mach",
    "ersetz",
    "aender",
    "aktualisier",
    "fueg",
    "ueberarbeit",
    "umschreib",
    "kuerz",
    "ergaenz",
    "loesch",
    "entfern",
)
_PROJECT_ONLY_REWRITE_TARGET = re.compile(
    r"\b(?:passage|paragraph|section|sentence|abschnitt|kapitel|satz|text)\w*\b",
    re.IGNORECASE,
)


def _is_adjacent_transposition(value: str, target: str) -> bool:
    """Return whether ``value`` swaps exactly one adjacent pair in ``target``."""

    if len(value) != len(target) or value == target:
        return False
    differences = [
        index for index, pair in enumerate(zip(value, target, strict=True)) if pair[0] != pair[1]
    ]
    return bool(
        len(differences) == 2
        and differences[1] == differences[0] + 1
        and value[differences[0]] == target[differences[1]]
        and value[differences[1]] == target[differences[0]]
    )


def _normalize_mutation_action_typos(message: str) -> str:
    """Correct only unambiguous adjacent swaps in explicit mutation verb stems."""

    command_match = re.match(
        r"\s{0,40}(?:(?:please|pls|bitte)\b[\s,:]{0,40})?"
        r"(?:(?:can\s+you|could\s+you|kannst\s+du|könntest\s+du|"
        r"koenntest\s+du)\b[\s,:]{0,40})?"
        r"(?:(?:please|pls|bitte)\b[\s,:]{0,40})?"
        r"(?P<action>[^\W\d_]+)",
        message,
        re.IGNORECASE | re.UNICODE,
    )
    command_action_span = command_match.span("action") if command_match is not None else None
    typo_command_context = not message.rstrip().endswith("?") and bool(
        re.search(r"\b(?:please|pls|bitte|mal|mla|neu|um)\b", message, re.IGNORECASE)
    )

    def normalize_token(match: re.Match[str]) -> str:
        token = match.group(0)
        folded = token.casefold()
        if not typo_command_context or match.span() != command_action_span:
            return folded
        for stem in _MUTATION_ACTION_STEMS:
            if len(folded) < len(stem):
                continue
            prefix = folded[: len(stem)]
            if _is_adjacent_transposition(prefix, stem):
                return stem + folded[len(stem) :]
        return folded

    return re.sub(r"[^\W\d_]+", normalize_token, message, flags=re.UNICODE)


def _requests_manuscript_mutation(message: str) -> bool:
    """Return whether the latest request clearly asks to modify this manuscript."""

    normalized = _normalize_mutation_action_typos(message)
    # A restriction on a different action is not a veto of the requested edit:
    # "rewrite this paragraph; do not publish or create sources" asks for a
    # proposal while explicitly limiting its effects. Keep negation local to
    # its clause; this classifier never authorizes applying the proposal.
    clauses = re.split(
        r"(?<=[.!?;])\s+|\n+|,\s*(?=(?:but|aber|do\s+not|don't|nothing|nicht|nichts)\b)",
        normalized,
    )
    for clause in clauses:
        if re.match(
            r"\s{0,40}(?:(?:please|pls|bitte|just|nur)\s{1,40}){0,8}"
            r"(?:explain|describe|tell\s+me|erkl(?:ä|ae)r\w*|beschreib\w*)"
            r"\s+(?:how|whether|why|wie|ob|warum)\b",
            clause,
        ):
            continue
        if _MANUSCRIPT_MUTATION_REQUEST.search(clause) and not (
            _NEGATED_MANUSCRIPT_MUTATION.search(clause)
        ):
            return True
    return False


def _project_only_rewrite_request(message: str) -> bool:
    """Identify bounded passage rewrites that need manuscript source, not research."""

    normalized = _normalize_mutation_action_typos(message)
    return bool(
        _requests_manuscript_mutation(message)
        and _PROJECT_ONLY_REWRITE_TARGET.search(normalized)
        and not _EXTERNAL_CONTEXT_REQUEST.search(normalized)
    )


def _wording_only_rewrite_request(message: str) -> bool:
    """Recognize explicitly fact-preserving rewrites without changing tool scope.

    Mentioning existing synthetic data or prohibiting new sources is not a
    request for outside evidence. Positive evidence requests remain outside
    this narrow guard because their new values need source-level validation.
    """

    normalized = _normalize_mutation_action_typos(message).casefold()
    if not (
        _requests_manuscript_mutation(message)
        and _LOCAL_EDIT_REQUEST.search(normalized)
        and (
            _PROJECT_ONLY_REWRITE_TARGET.search(normalized)
            or re.search(r"\b(?:absatz|absätz\w*|absaetz\w*)\b", normalized)
        )
        and re.search(
            r"\b(?:keep|preserv(?:e|ing)|retain|maintain)\b[^.!?;]{0,60}"
            r"\b(?:meaning|facts?|counts?|numbers?|values?|details?)\b"
            r"|\b(?:keep|preserv(?:e|ing)|retain|maintain)\s+exactly\s+"
            r"(?:\d+(?:[.,]\d+)?|zero|one|two|three|four|five|six|seven|eight|nine|"
            r"ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|"
            r"nineteen|twenty)\b"
            r"|\b(?:without\s+(?:changing|adding|inventing)|do\s+not\s+(?:change|add|invent)|"
            r"don't\s+(?:change|add|invent)|no\s+new)\b[^.!?;]{0,40}"
            r"\b(?:facts?|counts?|numbers?|values?|details?|meaning)\b"
            r"|\b(?:behalt\w*|beibehalt\w*|erhalt\w*|bewahr\w*)\b[^.!?;]{0,60}"
            r"\b(?:bedeutung|aussage\w*|fakt\w*|zahl\w*|zähl\w*|zaehl\w*|wert\w*)\b"
            r"|\b(?:keine\s+neuen|ohne\s+neue)\s+(?:fakt\w*|zahl\w*|detail\w*)\b"
            r"|\b(?:fakt\w*|zahl\w*|wert\w*|bedeutung)\b[^.!?;]{0,40}"
            r"\b(?:unverändert|unveraendert|beibehalten)\b",
            normalized,
        )
        and not re.search(
            r"\b(?:do\s+not|don't|never|without)\s+(?:keep\w*|preserv\w*|retain\w*)\b",
            normalized,
        )
    ):
        return False
    external_request = re.compile(
        r"\b(?:search|browse|look\s+up|research(?=\s+(?:the|a|an|new|latest|current)\b)|"
        r"recherchier\w*|such\w*|"
        r"use|using|consult|cite|citing|read|add|include|incorporat\w*|compare|"
        r"check|verify|fetch|retrieve|based\s+on|nutz\w*|verwend\w*|lies|"
        r"les\w*|zitier\w*|ergänz\w*|ergaenz\w*|übernimm|uebernimm|"
        r"basierend\s+auf)\b[^.!?;]{0,64}?"
        r"\b(?:web|internet|online|sources?|papers?|literature|study|studies|interviews?|"
        r"transcripts?|surveys?|datasets?|evidence|references?|quell\w*|literatur|"
        r"studie\w*|transkript\w*|umfrage\w*|datensatz\w*|datensätz\w*|beleg\w*|"
        r"(?:external|linked|uploaded|new|published|latest)\s+(?:data|results?|statistics)|"
        r"(?:externe\w*|verknüpfte\w*|neue\w*)\s+(?:daten|ergebnis\w*))\b"
    )
    clauses = re.split(r"[.!?;\n]|\b(?:but|aber)\b", normalized)
    for clause in clauses:
        for match in external_request.finditer(clause):
            negated_prefix = re.search(
                r"\b(?:do\s+not|don't|never|without|nicht|keinesfalls)\s+"
                r"(?:(?:also|ever|again|auch|bitte)\s+){0,2}$",
                clause[: match.start()],
            )
            # Keep a coordinated prohibition local: "do not change other
            # sections or add sources" does not positively request sources.
            negated_coordination = re.search(
                r"\b(?:do\s+not|don't|never)\s+"
                r"(?:change|edit|modify|publish|create|remove|delete|add)\b"
                r"[^.!?;]{0,72}\b(?:or|nor)\s+$",
                clause[: match.start()],
            )
            negated_action = re.search(r"\b(?:keine\w*|nicht(?!\s+nur\b))\b", match.group())
            if not negated_prefix and not negated_coordination and not negated_action:
                return False
    return True


def _requests_template_cleanup(message: str) -> bool:
    """Return whether a full draft must replace initial template content."""

    if not _requests_manuscript_mutation(message):
        return False
    return bool(
        _TEMPLATE_CLEANUP_REQUEST.search(message) or _FULL_DOCUMENT_DRAFT_REQUEST.search(message)
    )


def is_local_writer_edit_request(
    message: str,
    selection: dict[str, Any] | None,
    *,
    has_compile_errors: bool = False,
) -> bool:
    """Return whether a selected-text edit can skip unrelated research context.

    This is intentionally narrow. Ambiguous writing requests, citation work,
    data-backed drafting, compile repair and cross-feature actions retain the
    iterative project/evidence catalogs and their on-demand tools.
    """

    quote = writer_selection_matching_quote(selection)
    if not quote or has_compile_errors:
        return False
    if _BROAD_WRITER_REQUEST.search(message):
        return False
    if not _LOCAL_EDIT_REQUEST.search(message):
        return False
    if _EXTERNAL_CONTEXT_REQUEST.search(message):
        return False
    return not workspace_actions_requested(message)
