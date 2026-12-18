"""Read-only tools of the Writer agent over the evidence linked to the manuscript."""

import re
from collections.abc import Collection
from typing import Any

from sixsentences_server.agent.loop import AgentTool, AgentToolResult
from sixsentences_server.core.models import WorkRecord
from sixsentences_server.writer.assistant.limits import (
    _AGENT_READ_MAX_CHARS,
    _AGENT_SEARCH_MAX_RESULTS,
    _MAX_PROJECT,
)
from sixsentences_server.writer.assistant.repair import _WriterRepairState
from sixsentences_server.writer.interview_context import render_interview_evidence
from sixsentences_server.writer.survey_context import render_survey_evidence


def _writer_evidence_tools(
    *,
    works: list[WorkRecord],
    citations: list[dict[str, Any]],
    attachments: list[dict[str, Any]] | None,
    datasets: list[str] | None,
    interview_evidence: list[dict[str, Any]] | None,
    survey_evidence: list[dict[str, Any]] | None,
    citation_receipts: set[str],
    source_read_receipts: set[str] | None = None,
    repair_state: _WriterRepairState | None = None,
    project_paths: Collection[str] = (),
) -> tuple[AgentTool, ...]:
    """Build bounded on-demand readers over linked manuscript evidence."""

    records: list[dict[str, Any]] = []
    for index, work in enumerate(works):
        citation_key = (
            str(citations[index].get("key") or "").strip() if index < len(citations) else ""
        )
        metadata = "\n".join(
            part
            for part in (
                f"Title: {work.title}",
                f"Authors: {', '.join(work.authors)}" if work.authors else "",
                f"Year: {work.year}" if work.year else "",
                f"Venue: {work.venue}" if work.venue else "",
                f"DOI: {work.doi}" if work.doi else "",
            )
            if part
        )
        abstract = str(work.abstract or "").strip()
        if abstract:
            abstract_prefix = metadata + ("\n" if metadata else "") + "Abstract: "
            receipt_start: int | None = len(abstract_prefix)
            content = abstract_prefix + abstract
            receipt_end: int | None = len(content)
        else:
            content = metadata + ("\n" if metadata else "") + "Abstract unavailable."
            receipt_start = None
            receipt_end = None
        records.append(
            {
                "handle": f"paper:{index + 1}",
                "kind": "paper",
                "title": work.title,
                "citation_key": citation_key,
                "content": content,
                "receipt_start": receipt_start,
                "receipt_end": receipt_end,
            }
        )
    for index, attachment in enumerate(attachments or []):
        filename = str(attachment.get("filename") or f"Source {index + 1}")
        key_match = re.search(r"\(cite as ([^)]+)\)", filename)
        content = str(attachment.get("text") or "")
        has_passage = bool(content.strip())
        records.append(
            {
                "handle": f"source:{index + 1}",
                "kind": "source",
                "title": filename,
                "citation_key": key_match.group(1).strip() if key_match else "",
                "content": content,
                "receipt_start": 0 if has_passage else None,
                "receipt_end": len(content) if has_passage else None,
            }
        )
    for index, dataset in enumerate(datasets or []):
        records.append(
            {
                "handle": f"dataset:{index + 1}",
                "kind": "dataset",
                "title": f"Linked dataset {index + 1}",
                "citation_key": "",
                "content": str(dataset),
            }
        )
    for index, evidence in enumerate(interview_evidence or []):
        records.append(
            {
                "handle": f"interview:{evidence.get('interview_id') or index + 1}",
                "kind": "interview",
                "title": str(evidence.get("title") or f"Interview {index + 1}"),
                "citation_key": "",
                "content": render_interview_evidence([evidence], source_offset=index),
            }
        )
    for index, evidence in enumerate(survey_evidence or []):
        records.append(
            {
                "handle": f"survey:{evidence.get('survey_id') or index + 1}",
                "kind": "survey",
                "title": str(evidence.get("title") or f"Survey {index + 1}"),
                "citation_key": "",
                "content": render_survey_evidence([evidence], source_offset=index),
            }
        )
    by_handle = {record["handle"]: record for record in records}
    normalized_project_paths = {
        normalized for path in project_paths for normalized in (str(path), f"./{path}")
    }
    read_coverage: dict[str, list[tuple[int, int]]] = {}

    def record_read_range(handle: str, start: int, end: int) -> None:
        """Remember the exact source spans already returned to this agent turn."""

        if end <= start:
            return
        ranges = sorted([*read_coverage.get(handle, []), (start, end)])
        merged: list[tuple[int, int]] = []
        for range_start, range_end in ranges:
            if merged and range_start <= merged[-1][1]:
                merged[-1] = (merged[-1][0], max(merged[-1][1], range_end))
            else:
                merged.append((range_start, range_end))
        read_coverage[handle] = merged

    def first_unread_range(handle: str, start: int, end: int) -> tuple[int, int] | None:
        """Return only the first contiguous span not already present in observations."""

        cursor = start
        for covered_start, covered_end in read_coverage.get(handle, []):
            if covered_end <= cursor:
                continue
            if covered_start > cursor:
                return cursor, min(end, covered_start)
            cursor = max(cursor, covered_end)
            if cursor >= end:
                return None
        return (cursor, end) if cursor < end else None

    def citation_receipt_for_range(
        record: dict[str, Any],
        start: int,
        end: int,
    ) -> str:
        """Return a citation key only when the range overlaps real source text."""

        citation_key = str(record.get("citation_key") or "")
        receipt_start = record.get("receipt_start")
        receipt_end = record.get("receipt_end")
        if (
            not citation_key
            or not isinstance(receipt_start, int)
            or not isinstance(receipt_end, int)
            or start >= receipt_end
            or end <= receipt_start
        ):
            return ""
        overlap = str(record.get("content") or "")[
            max(start, receipt_start) : min(end, receipt_end)
        ]
        return citation_key if overlap.strip() else ""

    def list_sources(_arguments: dict[str, Any]) -> AgentToolResult:
        catalog = [
            {
                "handle": record["handle"],
                "kind": record["kind"],
                "title": record["title"],
                "citation_key": record["citation_key"] or None,
                "characters": len(record["content"]),
            }
            for record in records
        ]
        return AgentToolResult(
            output={"source_count": len(catalog), "sources": catalog},
            summary=f"Listed {len(catalog)} linked evidence sources.",
        )

    def read_source(arguments: dict[str, Any]) -> AgentToolResult:
        handle = str(arguments.get("handle") or "").strip()
        record = by_handle.get(handle)
        if record is None:
            return AgentToolResult(
                output={"error": "Unknown source handle."},
                summary="The requested source handle is not linked to this manuscript.",
                success=False,
            )
        offset = arguments.get("offset", 0)
        if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
            return AgentToolResult(
                output={"error": "offset must be a non-negative integer."},
                summary="The evidence read offset was invalid.",
                success=False,
            )
        # Chunk size is server-owned. Letting the model choose tiny windows made
        # ordinary interview reads take several avoidable round trips and enabled
        # differently-sized requests to reread content already in observations.
        size = _AGENT_READ_MAX_CHARS
        content = record["content"]
        if offset >= len(content):
            return AgentToolResult(
                output={
                    "status": "end_of_source",
                    "handle": handle,
                    "kind": record["kind"],
                    "title": record["title"],
                    "citation_key": record["citation_key"] or None,
                    "citation_receipt": None,
                    "requested_offset": offset,
                    "offset": len(content),
                    "next_offset": len(content),
                    "total_characters": len(content),
                    "content": "",
                    "truncated": False,
                },
                summary=f"Reached the end of {record['title']}.",
            )
        requested_end = min(len(content), offset + size)
        unread_range = first_unread_range(handle, offset, requested_end)
        if unread_range is None:
            guidance = repair_state.guidance if repair_state is not None else ""
            return AgentToolResult(
                output={
                    "status": "already_available",
                    "handle": handle,
                    "kind": record["kind"],
                    "title": record["title"],
                    "citation_key": record["citation_key"] or None,
                    "citation_receipt": None,
                    "offset": offset,
                    "next_offset": requested_end,
                    "total_characters": len(content),
                    "content": "",
                    "truncated": requested_end < len(content),
                    "covered_ranges": [list(item) for item in read_coverage.get(handle, [])],
                    "next_step": guidance
                    or ("Continue from the evidence already returned; do not reread it."),
                },
                summary=(
                    "That evidence range is already available in this task. "
                    + (
                        guidance
                        if guidance
                        else "Continue from the existing evidence instead of reading it again."
                    )
                ),
            )
        read_start, read_end = unread_range
        excerpt = content[read_start:read_end]
        record_read_range(handle, read_start, read_end)
        if source_read_receipts is not None and first_unread_range(handle, 0, len(content)) is None:
            source_read_receipts.add(handle)
        citation_key = record["citation_key"]
        receipt = citation_receipt_for_range(record, read_start, read_end)
        if receipt:
            citation_receipts.add(receipt)
        return AgentToolResult(
            output={
                "handle": handle,
                "kind": record["kind"],
                "title": record["title"],
                "citation_key": citation_key or None,
                "citation_receipt": receipt or None,
                "requested_offset": offset,
                "offset": read_start,
                "next_offset": read_end,
                "total_characters": len(content),
                "content": excerpt,
                "truncated": read_end < len(content),
            },
            summary=(
                f"Read {len(excerpt)} characters from {record['title']}"
                + (
                    f" with citation receipt {receipt}."
                    if receipt
                    else "; no supporting passage was read for a citation receipt."
                    if citation_key
                    else "."
                )
            ),
        )

    def read_source_preflight(arguments: dict[str, Any]) -> AgentToolResult | None:
        """Reuse covered evidence or redirect a pending manuscript repair."""

        repair = repair_state.preflight("read_source") if repair_state is not None else None
        if repair is not None:
            return repair
        handle = str(arguments.get("handle") or "").strip()
        if handle in normalized_project_paths:
            return AgentToolResult(
                output={
                    "status": "wrong_tool",
                    "provided_kind": "project_path",
                    "required_tool": "read_file",
                    "path": handle[2:] if handle.startswith("./") else handle,
                },
                summary=(
                    "This value is a manuscript path, not an evidence handle. Use "
                    "read_file for that project path."
                ),
                success=False,
                error_code="wrong_tool",
            )
        record = by_handle.get(handle)
        offset = arguments.get("offset", 0)
        if record is None or isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
            return None
        if offset >= len(record["content"]):
            return AgentToolResult(
                output={
                    "status": "end_of_source",
                    "handle": handle,
                    "requested_offset": offset,
                    "offset": len(record["content"]),
                    "next_offset": len(record["content"]),
                    "total_characters": len(record["content"]),
                    "content": "",
                },
                summary=f"Reached the end of {record['title']}.",
            )
        requested_end = min(len(record["content"]), offset + _AGENT_READ_MAX_CHARS)
        if first_unread_range(handle, offset, requested_end) is not None:
            return None
        return AgentToolResult(
            output={
                "status": "already_available",
                "handle": handle,
                "offset": offset,
                "next_offset": requested_end,
                "total_characters": len(record["content"]),
                "content": "",
            },
            summary=(
                "That evidence range is already available. Continue from the existing "
                "observation without reading it again."
            ),
        )

    def evidence_search_preflight(_arguments: dict[str, Any]) -> AgentToolResult | None:
        """Keep an anchor or compile repair focused on the manuscript itself."""

        return repair_state.preflight("search_evidence") if repair_state is not None else None

    def search_evidence(arguments: dict[str, Any]) -> AgentToolResult:
        query = str(arguments.get("query") or "").strip()
        if not query or len(query) > 500:
            return AgentToolResult(
                output={"error": "query must contain 1 to 500 characters."},
                summary="The evidence search query was invalid.",
                success=False,
            )
        requested_kinds = arguments.get("kinds")
        allowed_kinds = (
            {str(kind).strip().casefold() for kind in requested_kinds if str(kind).strip()}
            if isinstance(requested_kinds, list)
            else set()
        )
        raw_limit = arguments.get("max_results", 12)
        if isinstance(raw_limit, bool) or not isinstance(raw_limit, int):
            return AgentToolResult(
                output={"error": "max_results must be an integer."},
                summary="The evidence search result limit was invalid.",
                success=False,
            )
        limit = min(_AGENT_SEARCH_MAX_RESULTS, max(1, raw_limit))
        pattern = re.compile(re.escape(query), re.IGNORECASE)
        matches: list[dict[str, Any]] = []
        for record in records:
            if allowed_kinds and record["kind"] not in allowed_kinds:
                continue
            for match in pattern.finditer(record["content"]):
                start = max(0, match.start() - 420)
                end = min(len(record["content"]), match.end() + 420)
                receipt = citation_receipt_for_range(record, match.start(), match.end())
                matches.append(
                    {
                        "handle": record["handle"],
                        "kind": record["kind"],
                        "title": record["title"],
                        "citation_key": record["citation_key"] or None,
                        "citation_receipt": receipt or None,
                        "offset": start,
                        "snippet": record["content"][start:end],
                    }
                )
                if len(matches) > limit:
                    break
            if len(matches) > limit:
                break
        truncated = len(matches) > limit
        if truncated:
            matches = matches[:limit]
        citation_receipts.update(
            str(match["citation_receipt"]) for match in matches if match.get("citation_receipt")
        )
        return AgentToolResult(
            output={
                "query": query,
                "matches": matches,
                "result_count": len(matches),
                "truncated": truncated,
            },
            summary=f"Found {len(matches)} linked evidence passages for {query!r}.",
        )

    return (
        AgentTool(
            name="list_sources",
            label="List linked evidence",
            description=(
                "List exact source handles, evidence kinds, titles, citation keys and sizes."
            ),
            input_schema={
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
            handler=list_sources,
            max_calls=1,
            effect="read",
        ),
        AgentTool(
            name="read_source",
            label="Read linked evidence",
            description=(
                "Read a bounded exact excerpt from one linked evidence handle. Use this "
                "before introducing that source's citation key into manuscript prose. "
                "Never reread a range already returned. After edit validation requests "
                "an anchor or compile repair, use read_file, search_project or "
                "compile_candidate instead of returning to the evidence."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "handle": {"type": "string", "minLength": 1, "maxLength": 500},
                    "offset": {
                        "type": "integer",
                        "minimum": 0,
                        "maximum": _MAX_PROJECT,
                    },
                },
                "required": ["handle"],
                "additionalProperties": False,
            },
            handler=read_source,
            max_calls=32,
            effect="read",
            preflight=read_source_preflight,
        ),
        AgentTool(
            name="search_evidence",
            label="Search linked evidence",
            description=(
                "Search literal passages across linked papers, sources, datasets, "
                "interviews and surveys. A matching supporting passage can create a "
                "citation receipt; title or metadata matches alone cannot."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "query": {"type": "string", "minLength": 1, "maxLength": 500},
                    "kinds": {
                        "type": "array",
                        "items": {
                            "type": "string",
                            "enum": [
                                "paper",
                                "source",
                                "dataset",
                                "interview",
                                "survey",
                            ],
                        },
                        "maxItems": 5,
                        "uniqueItems": True,
                    },
                    "max_results": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": _AGENT_SEARCH_MAX_RESULTS,
                    },
                },
                "required": ["query"],
                "additionalProperties": False,
            },
            handler=search_evidence,
            max_calls=24,
            effect="read",
            preflight=evidence_search_preflight,
        ),
    )
