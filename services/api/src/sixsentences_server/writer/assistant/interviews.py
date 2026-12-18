"""Interview attribution in proposed edits: requested quotes, speakers and timestamps."""

import re
from typing import Any

from sixsentences_server.writer.artifacts import tex_escape

_INTERVIEW_QUOTE_REQUEST = re.compile(
    r"\b(?:verbatim|direct\s+quote|exact\s+quote|quote|wörtlich\w*|"
    r"woertlich\w*|direkt\w*\s+zitat|zitat\w*)\b",
    re.IGNORECASE,
)
_INTERVIEW_SPEAKER_REQUEST = re.compile(
    r"\b(?:speaker|sprecher\w*)\b",
    re.IGNORECASE,
)
_INTERVIEW_TIMESTAMP_REQUEST = re.compile(
    r"\b(?:timestamp|time\s*code|zeitangabe\w*|zeitstempel\w*)\b",
    re.IGNORECASE,
)


def _transcript_timestamp(milliseconds: int) -> str:
    """Render a transcript offset in the same compact form shown to the model."""

    seconds = max(0, milliseconds // 1_000)
    return f"{seconds // 60:02d}:{seconds % 60:02d}"


def _contains_source_text(haystack: str, source_text: str) -> bool:
    """Match exact evidence in either plain text or its safe LaTeX form."""

    folded = haystack.casefold()
    raw = source_text.strip()
    if not raw:
        return False
    return raw.casefold() in folded or tex_escape(raw).casefold() in folded


def _has_requested_interview_attribution(
    message: str,
    edits: list[dict[str, Any]],
    interview_evidence: list[dict[str, Any]],
    project_files: dict[str, str] | None = None,
) -> bool:
    """Verify requested attribution in the source produced by the edit sequence.

    Models occasionally return two individually applicable edits for the same
    anchor. Looking at replacement strings in isolation can then approve a
    quote that disappears when the edits are applied in order. Projecting the
    sequence first checks what the author would actually receive.
    """

    require_quote = bool(_INTERVIEW_QUOTE_REQUEST.search(message))
    require_speaker = bool(_INTERVIEW_SPEAKER_REQUEST.search(message))
    require_timestamp = bool(_INTERVIEW_TIMESTAMP_REQUEST.search(message))
    if not (require_quote or require_speaker or require_timestamp):
        return True
    applied_edits: list[tuple[str, str]] = []
    if project_files is None:
        proposed = "\n".join(
            str(edit.get("replace") or "") for edit in edits if edit.get("applicable")
        ).casefold()
    else:
        projected = dict(project_files)
        for edit in edits:
            if not edit.get("applicable"):
                continue
            path = str(edit.get("path") or "")
            find = str(edit.get("find") or "")
            if not path or not find or path not in projected:
                continue
            if projected[path].count(find) != 1:
                continue
            replacement = str(edit.get("replace") or "")
            applied_edits.append((find, replacement))
            projected[path] = projected[path].replace(find, replacement, 1)
        proposed = "\n".join(projected.values()).casefold()
    if not proposed:
        return False
    for context in interview_evidence:
        for passage in context.get("passages") or []:
            if not isinstance(passage, dict):
                continue
            quote = str(passage.get("text") or "").strip()
            speaker = str(passage.get("speaker") or "").strip().casefold()
            timestamp = _transcript_timestamp(int(passage.get("start_ms") or 0))
            quote_ok = not require_quote or _contains_source_text(proposed, quote)
            if quote_ok and require_quote and project_files is not None:
                # An earlier copy elsewhere in the manuscript must not mask an
                # edit that corrupts the exact source quote it replaces. Every
                # applicable edit that touches this quote has to preserve it in
                # its own replacement.
                touching_replacements = [
                    replacement
                    for find, replacement in applied_edits
                    if _contains_source_text(find, quote)
                ]
                if touching_replacements:
                    quote_ok = all(
                        _contains_source_text(replacement, quote)
                        for replacement in touching_replacements
                    )
            speaker_ok = not require_speaker or bool(speaker and speaker in proposed)
            timestamp_ok = not require_timestamp or timestamp in proposed
            if quote_ok and speaker_ok and timestamp_ok:
                return True
    return False


def _repair_requested_interview_attribution(
    message: str,
    edits: list[dict[str, Any]],
    interview_evidence: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Add requested source labels from one exact linked transcript passage.

    This fallback is intentionally narrow. It only augments an already
    applicable edit whose proposed prose overlaps the linked interview
    evidence. It never invents a quote, speaker or timestamp and never creates
    a replacement research artifact.
    """

    require_quote = bool(_INTERVIEW_QUOTE_REQUEST.search(message))
    require_speaker = bool(_INTERVIEW_SPEAKER_REQUEST.search(message))
    require_timestamp = bool(_INTERVIEW_TIMESTAMP_REQUEST.search(message))
    if not (require_quote or require_speaker or require_timestamp):
        return edits
    for context in interview_evidence:
        passages = context.get("passages") or []
        analysis_text = str(context.get("analysis_text") or "")
        for passage in passages:
            if not isinstance(passage, dict):
                continue
            quote = str(passage.get("text") or "").strip()
            speaker = str(passage.get("speaker") or "").strip()
            timestamp = _transcript_timestamp(int(passage.get("start_ms") or 0))
            evidence_terms = {
                token.casefold()
                for token in re.findall(r"[^\W\d_]{5,}", f"{analysis_text} {quote}")
            }
            for index, edit in enumerate(edits):
                if not edit.get("applicable"):
                    continue
                replacement = str(edit.get("replace") or "")
                replacement_terms = {
                    token.casefold() for token in re.findall(r"[^\W\d_]{5,}", replacement)
                }
                if not evidence_terms.intersection(replacement_terms):
                    continue
                additions: list[str] = []
                folded = replacement.casefold()
                if require_quote and quote and not _contains_source_text(folded, quote):
                    additions.append(f"``{tex_escape(quote)}''")
                labels: list[str] = []
                if require_speaker and speaker and speaker.casefold() not in folded:
                    labels.append(tex_escape(speaker))
                if require_timestamp and timestamp not in replacement:
                    labels.append(timestamp)
                if labels:
                    additions.append(f"({', '.join(labels)})")
                if not additions:
                    return edits
                repaired = [dict(item) for item in edits]
                repaired[index]["replace"] = replacement.rstrip() + " " + " ".join(additions)
                return repaired
    return edits
