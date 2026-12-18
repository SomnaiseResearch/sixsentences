"""Highlight annotation of PDF pages and location of quoted passages."""

import re
import unicodedata
from typing import Any

from sixsentences_server.chat.model_json import _extract_json_object
from sixsentences_server.core.textutil import strip_dashes
from sixsentences_server.llm.base import BudgetExceededError, LLMConfigError, TaskType
from sixsentences_server.llm.pool import LLMPool

ANNOTATE_SYSTEM = (
    "You mark the passages of a paper a careful reader would underline. "
    "Given per-page text, respond with STRICT JSON only: "
    '{"highlights": [{"page": <1-based page number>, '
    '"quote": "<VERBATIM substring copied exactly from that page\'s text: '
    "COMPLETE consecutive sentences, from one sentence up to a whole "
    'paragraph (80 to 900 characters), never a clipped fragment>", '
    '"note": "<one plain sentence on why this passage matters>"}]} '
    "with 2 to 10 highlights. YOU decide how many and how long: mark as "
    "much as the paper's substance warrants — a dense results or "
    "conclusions page may deserve several long blocks, a thin section "
    "none — and prefer marking the WHOLE claim, result or argument over a "
    "snippet of it. Pick only passages that carry the paper's substance: "
    "the central claim or contribution, the headline results with their "
    "actual numbers, the decisive pieces of evidence, key limitations, the "
    "main takeaway of the conclusion. Skip background, related work, "
    "definitions and citation lists. Each highlight must cover a DIFFERENT "
    "finding — never the same point twice, even reworded — and together they "
    "should let someone grasp the paper without reading it. Copy each quote "
    "character-for-character from the page text, including any typos or odd "
    "spacing; never paraphrase inside quote. No prose outside the JSON, "
    "never em dashes."
)

_ANNOTATE_PAGES = 24
_ANNOTATE_PAGE_CHARS = 3_600  # deep enough into two-column pages for claims
_ANNOTATE_TARGET = 3  # fewer verified survivors than this triggers one retry

_HIGHLIGHT_COUNT_WORDS = {
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "ein": 1,
    "eine": 1,
    "einen": 1,
    "zwei": 2,
    "drei": 3,
    "vier": 4,
    "fuenf": 5,
    "funf": 5,
    "fünf": 5,
    "sechs": 6,
    "sieben": 7,
    "acht": 8,
    "neun": 9,
    "zehn": 10,
}


def _requested_highlight_count(focus: str) -> int | None:
    """Return an explicit beginner-style highlight count, if requested."""

    count_token = (
        r"(?:\d{1,2}|one|two|three|four|five|six|seven|eight|nine|ten|"
        r"ein(?:e|en)?|zwei|drei|vier|f(?:ue|u|ü)nf|sechs|sieben|acht|neun|zehn)"
    )
    patterns = (
        rf"\b(?:genau|exakt|exactly)\s+(?P<count>{count_token})\b",
        rf"\b(?:markier\w*|highlight\w*)\s+(?:mir\s+)?(?:bitte\s+)?"
        rf"(?:genau|exakt|exactly)\s+(?P<count>{count_token})\b",
    )
    for pattern in patterns:
        match = re.search(pattern, focus, re.IGNORECASE)
        if match is None:
            continue
        raw = match.group("count").casefold()
        count = int(raw) if raw.isdigit() else _HIGHLIGHT_COUNT_WORDS.get(raw)
        if count is not None:
            return max(1, min(count, 10))
    return None


# PDFs carry ligatures (ﬁ ﬂ), curly quotes and soft hyphens that a model
# "copying verbatim" renders as plain characters — without folding these,
# verification eats exactly the substantial claim sentences (they all
# contain "find"/"significant"/...) and only ligature-free quotes survive
_CHAR_FOLD = str.maketrans(
    {
        "‘": "'",
        "’": "'",
        "“": '"',
        "”": '"',
        "–": "-",
        "—": "-",
        "­": "",  # soft hyphen
    }
)


def _norm_ws(text: str) -> str:
    folded = unicodedata.normalize("NFKC", text).translate(_CHAR_FOLD)
    # line-break hyphenation ("informa- tion") rejoins; then hyphens drop
    # entirely so compound variance (multi-document vs multidocument) folds
    folded = re.sub(r"-\s+", "", folded).replace("-", "")
    return re.sub(r"\s+", " ", folded).strip().lower()


def _norm_loose(text: str) -> str:
    """Digit-blind comparison form: preprints carry margin line numbers that
    the extractor glues to line ends ("Decoupled1 Security"), so a faithful
    copy of the READABLE text fails verbatim matching at every line break.
    Dropping digits on BOTH sides folds that away; content numbers ("50%")
    vanish from both sides too, so equality is preserved."""
    return re.sub(r"\s+", " ", re.sub(r"\d+", "", _norm_ws(text))).strip()


def _locate_quote(quote: str, pages: list[str], claimed: int) -> int | None:
    """The page the quote is VERBATIM on: the claimed page first, then its
    neighbours (models routinely slip by one against [page N] markers).
    Exact fold first, digit-blind second (margin line numbers). A quote
    found nowhere stays None — invented text never ships."""
    candidates = [page for page in (claimed, claimed - 1, claimed + 1) if 1 <= page <= len(pages)]
    normed = _norm_ws(quote)
    for candidate in candidates:
        if normed in _norm_ws(pages[candidate - 1]):
            return candidate
    loose = _norm_loose(quote)
    if len(loose) >= 40:  # digit-blind matching needs enough letters left
        for candidate in candidates:
            if loose in _norm_loose(pages[candidate - 1]):
                return candidate
    return None


def _annotate_once(
    pool: LLMPool, prompt: str, pages: list[str]
) -> tuple[list[dict[str, Any]], int]:
    """One annotate call; returns (verified highlights, raw count proposed)."""
    try:
        response = pool.complete(
            # paragraph-length quotes: ten block highlights need room,
            # and a truncated JSON parses as zero highlights
            TaskType.CHAT,
            system=ANNOTATE_SYSTEM,
            prompt=prompt,
            max_tokens=_ANNOTATE_MAX_TOKENS,
        )
    except LLMConfigError:
        return [], 0
    data = _extract_json_object(response.text) or {}
    raw = [item for item in (data.get("highlights") or [])[:12] if isinstance(item, dict)]
    verified: list[dict[str, Any]] = []
    for item in raw:
        try:
            page = int(item.get("page", 0))
        except (TypeError, ValueError):
            continue
        quote = str(item.get("quote", "")).strip()
        note = strip_dashes(str(item.get("note", "")).strip())
        if not (1 <= page <= len(pages)) or len(quote) < 40:
            continue  # a mini fragment is exactly what readers complained about
        located = _locate_quote(quote, pages, page)
        if located is None:
            continue  # the model paraphrased — an invented highlight never ships
        verified.append({"page": located, "quote": quote, "note": note})
    return verified, len(raw)


_ANNOTATE_MAX_TOKENS = 4000


def annotation_cost(pool: LLMPool, focus: str) -> tuple[float, int]:
    """The projected cost of the first highlight pass over a full paper, and its output cap.

    The pages are not known before the paper is opened, so the prompt is taken
    at its largest: every page the pass reads, at its full length.
    """
    longest = "\n\n".join(
        f"[page {index + 1}] " + "x" * _ANNOTATE_PAGE_CHARS for index in range(_ANNOTATE_PAGES)
    )
    prompt = f"Reader's focus: {focus}\n\n{longest}"
    cost = pool.projected_cost(
        TaskType.CHAT, system=ANNOTATE_SYSTEM, prompt=prompt, max_tokens=_ANNOTATE_MAX_TOKENS
    )
    return cost, _ANNOTATE_MAX_TOKENS


def _annotate_pages(pool: LLMPool, focus: str, pages: list[str]) -> list[dict[str, Any]]:
    """Ask the model for highlights, then VERIFY each quote against its page —
    a highlight that is not literally in the paper is dropped, never shown.
    When verification eats most of the set, one corrective pass demands
    character-exact copies, so a mark-up wish yields a real spread of
    passages instead of a lucky survivor or two."""
    numbered = [
        f"[page {index + 1}] {text[:_ANNOTATE_PAGE_CHARS]}"
        for index, text in enumerate(pages[:_ANNOTATE_PAGES])
        if text.strip()
    ]
    if not numbered:
        return []
    requested_count = _requested_highlight_count(focus)
    count_instruction = (
        f"\nThe reader explicitly requested exactly {requested_count} highlights. "
        f"Return exactly {requested_count} distinct highlights."
        if requested_count is not None
        else ""
    )
    base_prompt = f"Reader's focus: {focus}{count_instruction}\n\n" + "\n\n".join(numbered)
    verified, _ = _annotate_once(pool, base_prompt, pages)
    # retry on a thin harvest AND on a dead first pass (garbled/truncated
    # JSON parses as zero proposals — a second attempt is one cheap call)
    target_count = requested_count or _ANNOTATE_TARGET
    if len(verified) < target_count:
        retry_prompt = (
            base_prompt + "\n\nYour previous attempt lost highlights because quotes were "
            "not copied verbatim. Copy each quote EXACTLY, character for "
            "character, from the page text above (keep typos and odd "
            "phrasing): complete sentences or paragraphs, 80 to 900 "
            "characters, covering "
            "DIFFERENT findings."
        )
        try:
            second, _ = _annotate_once(pool, retry_prompt, pages)
        except BudgetExceededError:
            second = []  # the paid first pass stays; only the correction is refused
        seen = {(h["page"], _norm_ws(h["quote"])) for h in verified}
        verified += [h for h in second if (h["page"], _norm_ws(h["quote"])) not in seen]
    return verified[: requested_count or 12]
