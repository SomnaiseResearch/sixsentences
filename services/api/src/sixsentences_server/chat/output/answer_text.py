"""Post-processing of answer text: citations, markdown tables and cleanup."""

import re
from typing import Any

from sixsentences_server.chat.work_ids import _WORK_ID_FRAGMENT
from sixsentences_server.core.answer_output import contains_internal_tool_syntax

# prompts ask for bare [W…] brackets, but models drift ("[W1 page 3]",
# "[W1, W2]") and every drifted bracket renders as raw text instead of a
# citation chip — so the contract is enforced mechanically after the call
_BRACKET_PAGE = re.compile(
    rf"\[\s*({_WORK_ID_FRAGMENT})[\s,;]*(?:pages?|pp\.?|p\.?|seite|s\.?)"
    r"\s*(\d+(?:\s*[-–]\s*\d+)?)\s*\]",
    re.IGNORECASE,
)
_BRACKET_MULTI = re.compile(
    rf"\[\s*({_WORK_ID_FRAGMENT}(?:\s*[,;]\s*{_WORK_ID_FRAGMENT})+)\s*\]",
    re.IGNORECASE,
)


_TABLE_SEPARATOR = re.compile(r"^\|(?:\s*:?-{2,}:?\s*\|)+\s*$")
_DECOR_LINE = re.compile(r"^\s*[-—_]{3,}\s*$")


def _split_table_row(line: str) -> list[str]:
    return [cell.strip() for cell in line.strip().strip("|").split("|")]


def _extract_markdown_tables(text: str) -> tuple[str, list[dict[str, Any]]]:
    """Markdown tables leave the prose and come back as interactive cards;
    the chat renders prose as plain text, so raw pipes would show. A short
    line directly above a table becomes its card title."""
    lines = text.split("\n")
    kept: list[str] = []
    tables: list[dict[str, Any]] = []
    index = 0
    while index < len(lines):
        line = lines[index].strip()
        nxt = lines[index + 1].strip() if index + 1 < len(lines) else ""
        if line.startswith("|") and line.count("|") >= 3 and _TABLE_SEPARATOR.match(nxt):
            columns = _split_table_row(line)
            index += 2
            rows: list[list[str]] = []
            while index < len(lines) and lines[index].strip().startswith("|"):
                rows.append(_split_table_row(lines[index]))
                index += 1
            title = ""
            while kept and (not kept[-1].strip() or _DECOR_LINE.match(kept[-1])):
                kept.pop()
            if (
                kept
                and 0 < len(kept[-1].strip()) <= 90
                and "|" not in kept[-1]
                and not kept[-1].strip().endswith((".", "!", "?"))
            ):
                title = kept.pop().strip().rstrip(":")
            if rows and len(columns) >= 2:
                tables.append({"title": title, "columns": columns, "rows": rows})
            else:  # a degenerate block stays as text rather than vanishing
                kept.append(line)
            kept.append("")
            continue
        kept.append(lines[index])
        index += 1
    if not tables:
        return text, []
    cleaned = [k for k in kept if not _DECOR_LINE.match(k)]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(cleaned)).strip(), tables


def _tidy_citations(text: str) -> str:
    text = _BRACKET_PAGE.sub(lambda m: f"[{m.group(1)}] (p. {m.group(2)})", text)
    return _BRACKET_MULTI.sub(
        lambda m: " ".join(f"[{part.strip()}]" for part in re.split(r"[,;]", m.group(1))),
        text,
    )


_LEADING_RESEARCH_PROMISE = re.compile(
    r"^\s*(?:(?:I(?:'ll| will)\s+(?:now\s+)?(?:search|look|browse|check)\b"
    r"|Ich\s+(?:werde\s+)?(?:jetzt\s+)?(?:suche|recherchiere|schaue|prüfe)\b)"
    r"[^.!?\n]*(?:[.!?]\s*|\n+))+",
    re.IGNORECASE,
)
_FALSE_TOOL_INCAPABILITY = re.compile(
    r"(?:I\s+(?:cannot|can't|am\s+unable\s+to|do\s+not\s+have\s+(?:the\s+)?ability\s+to)"
    r"(?=[^.!?\n]{0,220}(?:browse|search|access))"
    r"(?=[^.!?\n]{0,220}(?:web|internet))"
    r"[^.!?\n]*(?:[.!?]|$)"
    r"|Ich\s+(?:kann|könnte|bin\s+nicht\s+in\s+der\s+Lage)"
    r"(?=[^.!?\n]{0,220}(?:nicht|keinen\s+Zugriff))"
    r"(?=[^.!?\n]{0,220}(?:Web|Internet|online))"
    r"(?=[^.!?\n]{0,220}(?:such|recherch|zugreif|durchsuch))"
    r"[^.!?\n]*(?:[.!?]|$))",
    re.IGNORECASE,
)
_FALSE_READER_INCAPABILITY = re.compile(
    r"(?:"
    r"(?:Unfortunately,?\s*)?I\s+(?:cannot|can't|am\s+unable\s+to|do\s+not\s+have\s+(?:the\s+)?ability\s+to)"
    r"(?=[^.!?\n]{0,240}(?:open|show|display|load|render))"
    r"(?=[^.!?\n]{0,240}(?:papers?|pdfs?|documents?|reader(?:\s+panel)?))"
    r"(?=[^.!?\n]{0,240}(?:this\s+environment|functionality|feature|capabilit|available))"
    r"[^.!?\n]*(?:[.!?]|$)"
    r"|(?:Leider\s+)?Ich\s+(?:kann|könnte|bin\s+nicht\s+in\s+der\s+Lage)"
    r"(?=[^.!?\n]{0,240}(?:nicht|keinen\s+Zugriff))"
    r"(?=[^.!?\n]{0,240}(?:öffn|oeffn|anzeig|zeig|lad|darstell))"
    r"(?=[^.!?\n]{0,240}(?:Paper|PDF|Dokument|Reader))"
    r"(?=[^.!?\n]{0,240}(?:Umgebung|Funktion|Feature|verfügbar|vorhanden))"
    r"[^.!?\n]*(?:[.!?]|$)"
    r")",
    re.IGNORECASE,
)


def _contains_internal_tool_syntax(text: str) -> bool:
    """Return whether model-only tool markup leaked into answer prose."""

    return contains_internal_tool_syntax(text)


def _strip_internal_tool_syntax(text: str, *, language: str) -> str:
    """Remove internal tool markup and never expose it as a user answer."""

    # Never salvage the prose around an invocation as proof of a completed
    # answer. The synthesis boundary retries before this defensive fallback.
    cleaned = "" if contains_internal_tool_syntax(text) else text.strip()
    if cleaned:
        return cleaned
    return (
        "Die Quellen wurden geprüft, aber die Antwort konnte nicht sauber formuliert werden. "
        "Bitte versuchen Sie diese Nachricht erneut."
        if language.casefold().startswith("de")
        else "The sources were checked, but the answer could not be composed cleanly. "
        "Please retry this message."
    )


def _remove_false_tool_incapacity(text: str, *, language: str) -> str:
    """Remove model boilerplate that contradicts the tools of this runtime.

    The router has already completed every allowed tool call before final
    synthesis. A model must therefore neither announce a future search nor
    claim that this product cannot browse. This normalizer does not claim that
    a search happened; it only states that the answer uses the material that
    is actually available in the conversation.
    """
    cleaned = _LEADING_RESEARCH_PROMISE.sub("", text, count=1)
    cleaned = _FALSE_READER_INCAPABILITY.sub("", cleaned)
    if not _FALSE_TOOL_INCAPABILITY.search(cleaned):
        cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
        cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
        return cleaned.strip()
    replacement = (
        "Für diese Antwort nutze ich die bereits in diesem Gespräch verfügbaren Quellen."
        if language.casefold().startswith("de")
        else "I am using the sources already available in this conversation for this answer."
    )
    cleaned = _FALSE_TOOL_INCAPABILITY.sub(replacement, cleaned)
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
    return re.sub(r"\n{3,}", "\n\n", cleaned).strip()


# the optional lead swallows announcement lines ("Der Eintrag lautet:") so
# no orphaned half-sentence survives the removal; RIS tolerates the single
# space models tend to type instead of the spec's two
_BIBTEX_BLOCK = re.compile(
    # multi-line entries (closing brace on its own line) AND compact
    # single-line ones with at most one level of nested braces
    r"(?:^[^\n]{0,90}:\s*\n+)?@\w+\s*\{(?:.*?\n\s*\}|(?:[^{}\n]|\{[^{}\n]*\})*\})",
    re.DOTALL | re.MULTILINE,
)
_RIS_BLOCK = re.compile(r"(?:^[^\n]{0,90}:\s*\n+)?^TY\s+-.*?^ER\s+-\s*$", re.DOTALL | re.MULTILINE)


def _strip_selfmade_citations(text: str) -> str:
    """The citation card is the single source of citation truth: a BibTeX or
    RIS block the model typed itself (told not to, but models drift) is
    removed — such blocks are subtly wrong where the card is verified."""
    stripped = _RIS_BLOCK.sub("", _BIBTEX_BLOCK.sub("", text))
    stripped = re.sub(r"\n{3,}", "\n\n", stripped).strip()
    return stripped if len(stripped) >= 40 else text
