"""Checks of proposed source edits and the deterministic deletion of a named section."""

import json
import re
from decimal import Decimal
from typing import Any

from sixsentences_server.writer.assistant.limits import MAX_WRITER_EDITS

_CITATION_COMMAND = re.compile(
    r"\\(?:cite|citep|citet|autocite|parencite|textcite)\*?"
    r"(?:\[[^\]]*\]){0,2}\{([^{}]+)\}",
    re.IGNORECASE,
)
_INCLUDE_GRAPHICS = re.compile(
    r"\\includegraphics(?:\[[^\]]*\])?\{([^{}]+)\}",
    re.IGNORECASE,
)


def _project_after_writer_edits(
    project_files: dict[str, str],
    edits: list[dict[str, Any]],
) -> dict[str, str]:
    """Project an already validated ordered edit set onto an in-memory project."""

    projected = dict(project_files)
    for edit in edits:
        path = str(edit.get("path") or "")
        find = str(edit.get("find") or "")
        replace = str(edit.get("replace") or "")
        source = projected.get(path)
        if source is None or not find or source.count(find) != 1:
            continue
        projected[path] = source.replace(find, replace, 1)
    return projected


def _citation_keys(source: str) -> set[str]:
    return {
        key.strip()
        for match in _CITATION_COMMAND.finditer(source)
        for key in match.group(1).split(",")
        if key.strip()
    }


def _asset_references(source: str) -> set[str]:
    return {
        match.group(1).strip().removeprefix("./")
        for match in _INCLUDE_GRAPHICS.finditer(source)
        if match.group(1).strip()
    }


def _known_asset_references(assets: list[str]) -> set[str]:
    known: set[str] = set()
    for raw in assets:
        asset = raw.strip().removeprefix("./")
        if not asset:
            continue
        known.add(asset)
        if "." in asset.rsplit("/", 1)[-1]:
            known.add(asset.rsplit(".", 1)[0])
    return known


def _edit_integrity_errors(
    *,
    find: str,
    replace: str,
    known_citations: set[str],
    known_assets: set[str],
    allow_new_references: bool,
) -> list[str]:
    """Reject only references newly introduced by this exact replacement."""

    introduced_citations = _citation_keys(replace) - _citation_keys(find)
    introduced_assets = _asset_references(replace) - _asset_references(find)
    errors: list[str] = []
    if not allow_new_references and introduced_citations:
        errors.append("New citations were not requested for this local edit")
    else:
        unknown_citations = sorted(introduced_citations - known_citations)
        if unknown_citations:
            errors.append("Unknown citation keys: " + ", ".join(unknown_citations))
    if not allow_new_references and introduced_assets:
        errors.append("New figures were not requested for this local edit")
    else:
        unknown_assets = sorted(introduced_assets - known_assets)
        if unknown_assets:
            errors.append("Unknown figure files: " + ", ".join(unknown_assets))
    return errors


def _rewrite_numeric_facts(text: str, *, include_words: bool = True) -> set[str]:
    """Normalize numeric literals and common EN/DE number words for a rewrite guard.

    This is a narrow fabrication check, not semantic entailment: it rejects new
    numbers but cannot prove that existing numbers keep their original meaning.
    """

    # Citation/asset identifiers are not prose evidence.
    prose = re.sub(
        r"\\(?:cite\w{0,20}|ref|eqref|label|includegraphics|url|href)"
        r"\*?(?:\[[^\]\n]{0,400}\])?\{[^}\n]{0,2000}\}",
        " ",
        text,
    )
    facts = {
        format(Decimal(match.replace(",", ".")).normalize(), "f")
        for match in re.findall(r"(?<![\w])\d{1,15}(?:[.,]\d{1,15})?(?![\w])", prose)
    }
    if not include_words:
        return facts
    words = (
        "zero null",
        "one eins first",
        "two zwei second",
        "three drei third",
        "four vier fourth",
        "five fünf fuenf fifth",
        "six sechs sixth",
        "seven sieben seventh",
        "eight acht eighth",
        "nine neun ninth",
        "ten zehn tenth",
        "eleven elf eleventh",
        "twelve zwölf zwoelf twelfth",
        "thirteen dreizehn",
        "fourteen vierzehn",
        "fifteen fünfzehn fuenfzehn",
        "sixteen sechzehn",
        "seventeen siebzehn",
        "eighteen achtzehn",
        "nineteen neunzehn",
        "twenty zwanzig",
    )
    tokens = set(re.findall(r"\b\w+\b", prose.casefold()))
    for value, variants in enumerate(words):
        if tokens.intersection(variants.split()):
            facts.add(str(value))
    return facts


def _validated_writer_edits(
    data: dict[str, Any],
    *,
    project_files: dict[str, str],
    active_path: str,
    known_citations: set[str],
    known_assets: set[str],
    allow_new_references: bool,
    rewrite_request: str | None = None,
) -> list[dict[str, Any]]:
    """Validate edits in the same order in which the client can apply them."""

    edits: list[dict[str, Any]] = []
    projected_files = dict(project_files)
    raw_edits = data.get("edits")
    edit_items = raw_edits if isinstance(raw_edits, list) else []
    for item in edit_items[:MAX_WRITER_EDITS]:
        if not isinstance(item, dict):
            continue
        path = str(item.get("path") or active_path).strip()
        find = str(item.get("find", ""))
        replace = str(item.get("replace", ""))
        source = projected_files.get(path)
        if not find or source is None or find == replace:
            continue
        occurrences = source.count(find)
        integrity_errors = _edit_integrity_errors(
            find=find,
            replace=replace,
            known_citations=known_citations,
            known_assets=known_assets,
            allow_new_references=allow_new_references,
        )
        if rewrite_request is not None:
            unsupported_numbers = _rewrite_numeric_facts(
                replace, include_words=False
            ) - _rewrite_numeric_facts(find + "\n" + rewrite_request)
            if unsupported_numbers:
                integrity_errors.append(
                    "The wording-only rewrite introduced unsupported numeric details: "
                    + ", ".join(sorted(unsupported_numbers))
                    + ". Preserve aggregate counts without inventing individual case IDs "
                    "or outcomes."
                )
        applicable = occurrences == 1 and not integrity_errors
        edits.append(
            {
                "path": path,
                "find": find,
                "replace": replace,
                "applicable": applicable,
                "occurrences": occurrences,
                "integrity_errors": integrity_errors,
            }
        )
        if applicable:
            projected_files[path] = source.replace(find, replace, 1)
    return edits


def _edit_anchor_catalog(
    project_files: dict[str, str],
    active_path: str,
    *,
    limit: int = 20,
) -> str:
    """Return bounded verbatim source blocks a repair pass may safely target."""

    ordered_paths = [
        active_path,
        *sorted(path for path in project_files if path != active_path),
    ]
    catalog: list[dict[str, str]] = []
    for path in ordered_paths:
        source = project_files.get(path, "")
        blocks = source.split("\n\n")
        for block in reversed(blocks):
            if not block or len(block) > 1_600 or source.count(block) != 1:
                continue
            catalog.append({"path": path, "find": block})
            if len(catalog) >= limit:
                return json.dumps(catalog, ensure_ascii=False)
    return json.dumps(catalog, ensure_ascii=False)


_SECTION_DELETE_REQUEST = re.compile(
    r"\b(?:delete|remove|lösch\w*|loesch\w*|entfern\w*)\b",
    re.IGNORECASE,
)
_SECTION_TARGETS: tuple[tuple[re.Pattern[str], tuple[str, ...]], ...] = (
    (
        re.compile(r"\b(?:results?|findings?|ergebnis\w*|befund\w*)\b", re.I),
        ("result", "finding", "ergebnis", "befund"),
    ),
    (
        re.compile(r"\b(?:discussion|diskussion)\w*\b", re.I),
        ("discussion", "diskussion"),
    ),
    (
        re.compile(r"\b(?:methods?|methodology|methodik|methode\w*)\b", re.I),
        ("method", "methodology", "methodik", "methode"),
    ),
    (
        re.compile(r"\b(?:conclusion|conclusions|fazit|schlussfolgerung\w*)\b", re.I),
        ("conclusion", "fazit", "schlussfolgerung"),
    ),
    (
        re.compile(r"\b(?:introduction|einleitung)\w*\b", re.I),
        ("introduction", "einleitung"),
    ),
)
_LATEX_SECTION = re.compile(
    r"(?m)^\\(?P<command>section|subsection|subsubsection)\*?\{(?P<title>[^{}]+)\}"
)


def _deterministic_section_deletion(
    message: str,
    project_files: dict[str, str],
    active_path: str,
) -> dict[str, str] | None:
    """Locate one explicitly named LaTeX section for a review-only deletion.

    This is a narrow fallback for a provider that acknowledges a destructive
    request but omits the concrete edit. It never applies the deletion. The
    client receives the exact source block as a proposal and retains the
    normal explicit author-confirmation step.
    """

    if not _SECTION_DELETE_REQUEST.search(message):
        return None
    aliases: tuple[str, ...] | None = None
    for request_pattern, candidate_aliases in _SECTION_TARGETS:
        if request_pattern.search(message):
            aliases = candidate_aliases
            break
    if aliases is None:
        return None
    paths = [
        active_path,
        *sorted(path for path in project_files if path != active_path),
    ]
    for path in paths:
        source = project_files.get(path, "")
        matches = list(_LATEX_SECTION.finditer(source))
        for index, match in enumerate(matches):
            title = match.group("title").casefold()
            if not any(alias in title for alias in aliases):
                continue
            command = match.group("command")
            level = {"section": 1, "subsection": 2, "subsubsection": 3}[command]
            end = len(source)
            for following in matches[index + 1 :]:
                following_level = {
                    "section": 1,
                    "subsection": 2,
                    "subsubsection": 3,
                }[following.group("command")]
                if following_level <= level:
                    end = following.start()
                    break
            block = source[match.start() : end]
            if block and source.count(block) == 1:
                return {"path": path, "find": block, "replace": ""}
    return None
