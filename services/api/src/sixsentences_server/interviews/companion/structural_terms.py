"""Structural section labels a synthesis may only repeat from its sources."""

from __future__ import annotations

import re
from typing import Any

from pydantic import BaseModel

from sixsentences_server.core.db import LiveCompanionSegmentRow
from sixsentences_server.interviews.companion.records import _canonical

STRUCTURAL_TERMS = (
    "Introduction",
    "Methodology",
    "Results",
    "Discussion",
    "Einleitung",
    "Methodik",
    "Ergebnisse",
    "Diskussion",
)


def _protected_structural_terms(
    segments: list[LiveCompanionSegmentRow],
) -> list[str]:
    """Return the bounded first exact spelling of labels present in raw text."""

    return _structural_terms_in_text("\n".join(row.text for row in segments))


def _structural_terms_in_text(value: str) -> list[str]:
    matches: list[tuple[int, str]] = []
    for term in STRUCTURAL_TERMS:
        match = re.search(rf"(?<!\w){re.escape(term)}(?!\w)", value, flags=re.IGNORECASE)
        if match is not None:
            matches.append((match.start(), match.group(0)))
    return [spelling for _offset, spelling in sorted(matches)[: len(STRUCTURAL_TERMS)]]


def _semantic_synthesis_value(value: Any) -> Any:
    """Remove receipt-only fields before checking generated terminology."""

    if isinstance(value, BaseModel):
        value = value.model_dump(mode="json")
    if isinstance(value, dict):
        return {
            key: _semantic_synthesis_value(item)
            for key, item in value.items()
            if key not in {"evidence", "summary_evidence", "source_session_ids"}
        }
    if isinstance(value, list):
        return [_semantic_synthesis_value(item) for item in value]
    return value


def _preserves_structural_terms(value: Any, terms: list[str]) -> bool:
    encoded = _canonical(_semantic_synthesis_value(value))
    result_terms = _structural_terms_in_text(encoded)
    return all(term in encoded for term in terms) and all(term in terms for term in result_terms)


def _source_structural_terms(
    segment_text: dict[tuple[str, str], str],
) -> list[str]:
    return _structural_terms_in_text("\n".join(segment_text.values()))
