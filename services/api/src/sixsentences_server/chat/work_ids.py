"""Work identifier and URL patterns shared by the chat modules."""

import re

_WORK_ID_FRAGMENT = r"(?:W\d+|pubmed:[1-9]\d{0,11})"
_WORK_ID_TOKEN = re.compile(_WORK_ID_FRAGMENT, re.IGNORECASE)
_OPENALEX_WORK_ID = re.compile(r"W[1-9]\d*", re.IGNORECASE)


def _normalize_work_id(value: str) -> str:
    """Normalize only recognized provider IDs; leave other text untouched."""

    stripped = value.strip()
    if stripped.casefold().startswith("pubmed:"):
        return stripped.casefold()
    if stripped[:1].casefold() == "w" and stripped[1:].isdigit():
        return f"W{stripped[1:]}"
    return stripped


_WORK_ID_IN = re.compile(
    r"(?<![\w:])(?:W\d{4,}|pubmed:[1-9]\d{0,11})(?![\w:])",
    re.IGNORECASE,
)
_URL_IN_MESSAGE = re.compile(r"https?://[^\s<>]+", re.IGNORECASE)

_ID_PATTERN = _WORK_ID_TOKEN


# DOI / arXiv ids inside web-result urls — the DETERMINISTIC bridge from a
# web search to real metadata (no model in the loop, nothing to hallucinate)
_DOI_IN_URL = re.compile(r"doi\.org/(10\.[^\s\"'<>?#]+)", re.IGNORECASE)
_ARXIV_IN_URL = re.compile(
    r"arxiv\.org/(?:abs|pdf|html)/(\d{4}\.\d{4,5})(?:v\d+)?",
    re.IGNORECASE,
)
