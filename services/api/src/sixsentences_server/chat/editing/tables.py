"""Data table extraction from papers and its cost estimate."""

import re
from typing import Any

from sixsentences_server.chat.model_json import _extract_json_object
from sixsentences_server.core.models import WorkRecord
from sixsentences_server.llm.base import BudgetExceededError, TaskType
from sixsentences_server.llm.pool import LLMPool

_EXTRACT_SYSTEM = (
    "You build a structured extraction table across research papers, the way "
    "a systematic reviewer fills a data-extraction sheet. Given the papers "
    "(title, abstract, and any full text) and the requested columns, respond "
    "with STRICT JSON only: "
    '{"rows": [{"work_id": "<provided source id>", "relevance": '
    '"direct|partial|unrelated", "entity_key": "<canonical comparison '
    'entity>", "values": {"<requested column>": '
    '"<cell>", ...}}, ...]}. Judge relevance against the supplied comparison '
    "objective, not merely shared keywords. entity_key identifies the distinct "
    "thing the user asked to compare: for papers/studies use the canonical study "
    "title; for requested extensions, models, methods, frameworks, datasets or "
    "other variants use that specific entity name. Different publications or "
    "versions of the same requested entity MUST use the same entity_key. A "
    "baseline, commentary or uptake study is only partial or unrelated when the "
    "objective asks for extensions or variants. Return every supplied work exactly once, using "
    "its exact id and the exact requested column names. GROUNDING is absolute: "
    "every cell must come from that paper's material. A concise paraphrase is "
    "allowed for research focus, method and findings when the source states "
    "the substance. When a value is absent, write exactly "
    '"not reported" — never guess, merge papers, infer a sample, or carry a '
    "value over from another paper. Keep cells short (a figure or one compact "
    "phrase); no citations or brackets inside cells."
)


_EXTRACTION_METADATA_COLUMNS: dict[str, str] = {
    "year": "year",
    "publication year": "year",
    "publikationsjahr": "year",
    "jahr": "year",
    "venue": "venue",
    "journal": "venue",
    "conference": "venue",
    "zeitschrift": "venue",
    "konferenz": "venue",
    "doi": "doi",
    "work type": "work_type",
    "publication type": "work_type",
    "publikationstyp": "work_type",
}


def _extraction_columns(columns: list[str]) -> list[str]:
    requested = columns or [
        "Research focus",
        "Method",
        "Sample or data",
        "Main finding",
        "Limitation",
    ]
    normalized: list[str] = []
    # The first column already identifies the paper by title and stable work
    # id. A second "Title" field wastes scarce horizontal space and made the
    # generated comparison in Quick Answer look like a two-column metadata
    # list instead of an evidence table.
    seen = {
        "paper",
        "paper title",
        "study",
        "study title",
        "title",
        "work",
        "work title",
        "source",
    }
    for value in requested[:8]:
        column = " ".join(str(value).strip().split())[:80]
        key = column.casefold()
        if not column or key in seen:
            continue
        seen.add(key)
        normalized.append(column)
    return normalized


def _metadata_extraction_value(work: WorkRecord, column: str) -> str | None:
    attribute = _EXTRACTION_METADATA_COLUMNS.get(column.casefold())
    if attribute is None:
        return None
    value = getattr(work, attribute)
    return str(value) if value not in (None, "") else "not reported"


_TABLE_MAX_WORKS = 50
_TABLE_BATCH = 8
_TABLE_CELL_CHARS = 500
_TABLE_FRAME_CHARS = 1_500


def _table_requests(
    works: list[WorkRecord], columns: list[str], evidence: dict[str, str], objective: str
) -> list[tuple[list[WorkRecord], str, int]]:
    """Each batch of a table extraction with the prompt and output cap of its call."""
    want = ", ".join(_extraction_columns(columns))
    bounded_works = works[:_TABLE_MAX_WORKS]
    requests: list[tuple[list[WorkRecord], str, int]] = []
    for offset in range(0, len(bounded_works), _TABLE_BATCH):
        batch = bounded_works[offset : offset + _TABLE_BATCH]
        evidence_budget = min(6_000, max(2_400, 36_000 // len(batch)))
        blocks: list[str] = []
        for work in batch:
            body = evidence.get(work.id) or work.abstract or ""
            meta = ", ".join(str(x) for x in (work.year, work.venue) if x)
            blocks.append(
                f"[{work.id}] {work.title}"
                + (f" ({meta})" if meta else "")
                + (f"\n{body[:evidence_budget]}" if body else "\n(no abstract available)")
            )
        prompt = (
            f"Comparison objective: "
            f"{objective.strip() or 'the requested evidence dimensions'}\n"
            f"Columns to extract (besides Paper): {want}\n\nPapers:\n\n" + "\n\n".join(blocks)
        )
        requests.append((batch, prompt, min(4_000, 800 + len(batch) * 300)))
    return requests


def table_extraction_cost(
    pool: LLMPool,
    works: list[WorkRecord],
    columns: list[str],
    evidence: dict[str, str],
    *,
    objective: str = "",
) -> float:
    """The projected cost of every call ``_extract_data_table`` makes over these works."""
    if len(works[:_TABLE_MAX_WORKS]) < 2:
        return 0.0
    return sum(
        pool.projected_cost(TaskType.CHAT, system=_EXTRACT_SYSTEM, prompt=prompt, max_tokens=cap)
        for _batch, prompt, cap in _table_requests(works, columns, evidence, objective)
    )


def table_output_chars(columns: list[str], rows: int) -> int:
    """The most characters a finished table of ``rows`` rows can hold, from its cell cap."""
    return rows * (len(_extraction_columns(columns)) + 1) * _TABLE_CELL_CHARS + _TABLE_FRAME_CHARS


def _extract_data_table(
    pool: LLMPool,
    works: list[WorkRecord],
    columns: list[str],
    evidence: dict[str, str],
    *,
    objective: str = "",
    max_rows: int | None = None,
    propagate_budget: bool = False,
) -> dict[str, Any] | None:
    """Fill a grounded extraction table over a bounded candidate set.

    Larger overviews are extracted in batches so an explicit 15-paper request
    is not silently truncated by one context window. Every batch must return a
    parseable row set; otherwise no polished but incomplete table is shown.
    With ``propagate_budget`` a call the budget refuses raises instead of
    reading as a table that could not be grounded.
    """
    requested_columns = _extraction_columns(columns)
    bounded_works = works[:_TABLE_MAX_WORKS]
    if len(bounded_works) < 2:
        return None
    cols = ["Paper", *requested_columns]
    width = len(cols)
    rows_by_id: dict[str, dict[str, str]] = {}
    relevance_by_id: dict[str, str] = {}
    entity_by_id: dict[str, str] = {}
    legacy_by_id: dict[str, list[str]] = {}

    for batch, prompt, max_tokens in _table_requests(works, columns, evidence, objective):
        try:
            response = pool.complete(
                TaskType.CHAT,
                system=_EXTRACT_SYSTEM,
                prompt=prompt,
                max_tokens=max_tokens,
            )
            data = _extract_json_object(response.text)
        except BudgetExceededError:
            if propagate_budget:
                raise
            return None
        except Exception:  # noqa: BLE001 - never publish a partial matrix
            return None
        if not isinstance(data, dict):
            return None
        raw_rows = data.get("rows", [])
        if not isinstance(raw_rows, list) or not raw_rows:
            return None
        batch_ids = {work.id for work in batch}
        matched_batch_row = False
        legacy_index = 0
        for raw_row in raw_rows:
            if isinstance(raw_row, dict):
                work_id = str(raw_row.get("work_id") or "").strip()
                values = raw_row.get("values")
                if work_id in batch_ids and isinstance(values, dict):
                    matched_batch_row = True
                    relevance = str(raw_row.get("relevance") or "").strip().casefold()
                    if relevance in {"direct", "partial", "unrelated"}:
                        relevance_by_id[work_id] = relevance
                    entity = " ".join(str(raw_row.get("entity_key") or "").strip().split())
                    if entity:
                        entity_by_id[work_id] = entity
                    rows_by_id[work_id] = {
                        " ".join(str(key).strip().split()).casefold(): str(value)
                        for key, value in values.items()
                    }
            elif isinstance(raw_row, list) and raw_row and legacy_index < len(batch):
                matched_batch_row = True
                legacy_by_id[batch[legacy_index].id] = [str(cell) for cell in raw_row]
                legacy_index += 1
        if not matched_batch_row:
            return None

    normalized_rows: list[tuple[int, int, list[str]]] = []
    unrelated_ids: list[str] = []
    duplicate_entity_ids: list[str] = []
    seen_entities: set[str] = set()
    relevance_order = {"direct": 0, "partial": 1, "": 2}
    for source_index, work in enumerate(bounded_works):
        if objective.strip() and relevance_by_id.get(work.id) == "unrelated":
            unrelated_ids.append(work.id)
            continue
        entity = entity_by_id.get(work.id) or work.title
        entity_key = re.sub(r"[^\w]+", " ", entity.casefold()).strip()
        if entity_key and entity_key in seen_entities:
            duplicate_entity_ids.append(work.id)
            continue
        if entity_key:
            seen_entities.add(entity_key)
        values = rows_by_id.get(work.id)
        legacy = legacy_by_id.get(work.id, [])
        row = [f"[{work.id}] {work.title}"]
        for column_index, column in enumerate(requested_columns, start=1):
            deterministic = _metadata_extraction_value(work, column)
            if deterministic is not None:
                cell = deterministic
            elif values is not None:
                cell = values.get(column.casefold(), "not reported")
            else:
                cell = legacy[column_index] if column_index < len(legacy) else "not reported"
            clean_cell = " ".join(str(cell).strip().split())[:_TABLE_CELL_CHARS]
            row.append(clean_cell or "not reported")
        row = (row + ["not reported"] * width)[:width]
        normalized_rows.append(
            (
                relevance_order.get(relevance_by_id.get(work.id, ""), 2),
                source_index,
                row,
            )
        )
    requested_limit = (
        max(2, min(50, int(max_rows))) if max_rows is not None else min(20, len(bounded_works))
    )
    rows = [row for _, _, row in sorted(normalized_rows)[:requested_limit]]
    if len(rows) < 2:
        return None
    evidence_cells = [cell for row in rows for cell in row[1:]]
    reported_cells = [cell for cell in evidence_cells if cell.casefold() != "not reported"]
    substantive_column_indexes = [
        index
        for index, column in enumerate(requested_columns, start=1)
        if column.casefold() not in _EXTRACTION_METADATA_COLUMNS
    ]
    substantive_cells = [row[index] for row in rows for index in substantive_column_indexes]
    substantive_reported = [cell for cell in substantive_cells if cell.casefold() != "not reported"]
    # A comparison containing only missing substantive values is not an
    # evidence table. Returning no artifact is more useful than presenting a
    # polished grid whose only real information is title/year metadata.
    if substantive_cells and not substantive_reported:
        return None
    dimensions = [
        column.strip()[:1].upper() + column.strip()[1:] for column in cols[1:3] if column.strip()
    ]
    title = " · ".join(dimensions) if dimensions else "Evidence comparison"
    return {
        "title": title,
        "columns": cols,
        "rows": rows,
        "selection": {
            "candidates": len(bounded_works),
            "included": len(rows),
            "requested": requested_limit,
            "excluded_unrelated": len(unrelated_ids),
            "excluded_work_ids": unrelated_ids,
            "excluded_duplicate_entities": len(duplicate_entity_ids),
            "duplicate_entity_work_ids": duplicate_entity_ids,
        },
        "coverage": {
            "reported": len(reported_cells),
            "total": len(evidence_cells),
            "fraction": (
                round(len(reported_cells) / len(evidence_cells), 3) if evidence_cells else 0.0
            ),
            "substantive_reported": len(substantive_reported),
            "substantive_total": len(substantive_cells),
            "substantive_fraction": (
                round(len(substantive_reported) / len(substantive_cells), 3)
                if substantive_cells
                else None
            ),
        },
    }
