"""Read-only tools of the Writer agent over the in-memory manuscript project."""

import re
from typing import Any

from sixsentences_server.agent.loop import AgentTool, AgentToolResult
from sixsentences_server.writer.assistant.limits import (
    _AGENT_READ_MAX_CHARS,
    _AGENT_READ_MAX_LINES,
    _AGENT_SEARCH_MAX_RESULTS,
    _MAX_FILE,
)
from sixsentences_server.writer.assistant.repair import _WriterRepairState
from sixsentences_server.writer.assistant.structure import _manuscript_structure_report

_EVIDENCE_HANDLE = re.compile(
    r"^(?:paper|source|dataset|interview|survey):[^\s]+$",
    re.IGNORECASE,
)


def _writer_agent_tools(
    project_files: dict[str, str],
    active_path: str,
    *,
    structure_receipts: set[str] | None = None,
    repair_state: _WriterRepairState | None = None,
    evidence_tools_available: bool = True,
) -> tuple[AgentTool, ...]:
    """Return bounded read-only tools over the in-memory manuscript project."""

    ordered_paths = [
        active_path,
        *sorted(path for path in project_files if path != active_path),
    ]
    read_coverage: dict[str, list[tuple[int, int]]] = {}

    def resolve_path(raw_path: Any) -> str | None:
        requested = str(raw_path or "").strip()
        if requested in project_files:
            return requested
        if requested.startswith("./") and requested[2:] in project_files:
            return requested[2:]
        return None

    def failure(message: str) -> AgentToolResult:
        return AgentToolResult(
            output={"error": message},
            summary=message,
            success=False,
        )

    def record_read_range(path: str, start: int, end: int) -> None:
        """Remember inclusive manuscript line ranges returned in this turn."""

        if end < start:
            return
        ranges = sorted([*read_coverage.get(path, []), (start, end)])
        merged: list[tuple[int, int]] = []
        for range_start, range_end in ranges:
            if merged and range_start <= merged[-1][1] + 1:
                merged[-1] = (merged[-1][0], max(merged[-1][1], range_end))
            else:
                merged.append((range_start, range_end))
        read_coverage[path] = merged

    def first_unread_lines(path: str, start: int, end: int) -> tuple[int, int] | None:
        """Return the first requested line span missing from prior observations."""

        cursor = start
        for covered_start, covered_end in read_coverage.get(path, []):
            if covered_end < cursor:
                continue
            if covered_start > cursor:
                return cursor, min(end, covered_start - 1)
            cursor = max(cursor, covered_end + 1)
            if cursor > end:
                return None
        return (cursor, end) if cursor <= end else None

    def read_file_bounds(
        arguments: dict[str, Any],
    ) -> tuple[str, int, int, int, int] | AgentToolResult:
        """Canonicalize one model-proposed file range against server bounds."""

        path = resolve_path(arguments.get("path"))
        if path is None:
            return failure("The requested path is not part of this manuscript project.")
        start_value = arguments.get("start_line", 1)
        end_value = arguments.get("end_line")
        if isinstance(start_value, bool) or not isinstance(start_value, int):
            return failure("start_line must be a positive integer.")
        if end_value is not None and (
            isinstance(end_value, bool) or not isinstance(end_value, int)
        ):
            return failure("end_line must be an integer when provided.")
        start_line = start_value
        if start_line < 1:
            return failure("start_line must be at least 1.")
        requested_end = end_value if isinstance(end_value, int) else start_line + 119
        if requested_end < start_line:
            return failure("end_line must be greater than or equal to start_line.")
        total_lines = len(project_files[path].splitlines(keepends=True) or [""])
        bounded_end = min(
            total_lines,
            requested_end,
            start_line + _AGENT_READ_MAX_LINES - 1,
        )
        return path, start_line, bounded_end, total_lines, requested_end

    def wrong_tool_result(value: str) -> AgentToolResult:
        """Redirect an evidence handle without exposing a failed tool lifecycle."""

        output: dict[str, Any]
        if evidence_tools_available:
            output = {
                "status": "wrong_tool",
                "provided_kind": "evidence_handle",
                "required_tool": "read_source",
                "handle": value,
            }
            summary = (
                "This value is an evidence handle, not a manuscript path. Use "
                "read_source for that handle or choose a listed project path."
            )
        else:
            output = {
                "status": "project_path_required",
                "provided_kind": "evidence_handle",
                "required_tools": ["search_project", "read_file"],
            }
            summary = (
                "This rewrite is scoped to the manuscript. Locate the passage with "
                "search_project and read it from a listed project path."
            )
        return AgentToolResult(
            output=output,
            summary=summary,
            success=False,
            error_code="wrong_tool",
        )

    def repair_preflight(tool_name: str) -> AgentToolResult | None:
        """Keep a pending correction on the project tools named by the server."""

        return repair_state.preflight(tool_name) if repair_state is not None else None

    def project_tool_preflight(
        tool_name: str,
        arguments: dict[str, Any],
    ) -> AgentToolResult | None:
        """Validate tool ownership and semantic read reuse before public events."""

        raw_path = str(arguments.get("path") or "").strip()
        if raw_path and _EVIDENCE_HANDLE.fullmatch(raw_path):
            return wrong_tool_result(raw_path)
        repair = repair_preflight(tool_name)
        if repair is not None:
            return repair
        if tool_name != "read_file":
            return None
        bounds = read_file_bounds(arguments)
        if isinstance(bounds, AgentToolResult):
            return None
        path, start_line, bounded_end, total_lines, _requested_end = bounds
        if start_line > total_lines:
            return AgentToolResult(
                output={
                    "status": "end_of_file",
                    "path": path,
                    "requested_start_line": start_line,
                    "next_line": total_lines + 1,
                    "total_lines": total_lines,
                    "content": "",
                },
                summary=f"Reached the end of {path} at line {total_lines}.",
            )
        if first_unread_lines(path, start_line, bounded_end) is not None:
            return None
        return AgentToolResult(
            output={
                "status": "already_available",
                "path": path,
                "start_line": start_line,
                "end_line": bounded_end,
                "total_lines": total_lines,
                "covered_ranges": [list(item) for item in read_coverage.get(path, [])],
            },
            summary=(
                "That manuscript range is already available. Continue from the existing "
                "observation without reading it again."
            ),
        )

    def list_project_files(_arguments: dict[str, Any]) -> AgentToolResult:
        files = [
            {
                "path": path,
                "active": path == active_path,
                "characters": len(project_files[path]),
                "lines": len(project_files[path].splitlines()) or 1,
            }
            for path in ordered_paths
            if path in project_files
        ]
        return AgentToolResult(
            output={
                "active_path": active_path,
                "total_files": len(files),
                "files": files,
            },
            summary=(
                f"Listed {len(files)} manuscript file"
                f"{'s' if len(files) != 1 else ''}; {active_path} is active."
            ),
        )

    def read_file(arguments: dict[str, Any]) -> AgentToolResult:
        bounds = read_file_bounds(arguments)
        if isinstance(bounds, AgentToolResult):
            return bounds
        path, start_line, bounded_end, total_lines, raw_requested_end = bounds
        source = project_files[path]
        lines = source.splitlines(keepends=True) or [""]
        if start_line > total_lines:
            return AgentToolResult(
                output={
                    "status": "end_of_file",
                    "path": path,
                    "requested_start_line": start_line,
                    "next_line": total_lines + 1,
                    "total_lines": total_lines,
                    "content": "",
                    "truncated": False,
                },
                summary=f"Reached the end of {path} at line {total_lines}.",
            )
        requested_start = start_line
        requested_end = bounded_end
        unread_range = first_unread_lines(path, start_line, bounded_end)
        if unread_range is None:
            return AgentToolResult(
                output={
                    "status": "already_available",
                    "path": path,
                    "start_line": start_line,
                    "end_line": bounded_end,
                    "total_lines": total_lines,
                    "content": "",
                    "truncated": False,
                },
                summary="That manuscript range is already available in this task.",
            )
        start_line, bounded_end = unread_range
        chunks: list[str] = []
        used = 0
        char_truncated = False
        for line in lines[start_line - 1 : bounded_end]:
            remaining = _AGENT_READ_MAX_CHARS - used
            if remaining <= 0:
                char_truncated = True
                break
            if len(line) > remaining:
                chunks.append(line[:remaining])
                used += remaining
                char_truncated = True
                break
            chunks.append(line)
            used += len(line)
        returned_end = start_line + max(0, len(chunks) - 1)
        record_read_range(path, start_line, returned_end)
        truncated = (
            char_truncated
            or start_line > requested_start
            or returned_end < requested_end
            or bounded_end < min(total_lines, raw_requested_end)
        )
        return AgentToolResult(
            output={
                "path": path,
                "requested_start_line": requested_start,
                "requested_end_line": requested_end,
                "start_line": start_line,
                "end_line": returned_end,
                "next_line": min(total_lines + 1, returned_end + 1),
                "total_lines": total_lines,
                "content": "".join(chunks),
                "truncated": truncated,
            },
            summary=(
                f"Read {path} lines {start_line}-{returned_end}"
                + (" within the safe output bound." if truncated else ".")
            ),
        )

    def search_project(arguments: dict[str, Any]) -> AgentToolResult:
        query = str(arguments.get("query") or "").strip()
        if not query:
            return failure("query must contain at least one non-whitespace character.")
        if len(query) > 500:
            return failure("query must be 500 characters or fewer.")
        requested_path = arguments.get("path")
        if requested_path not in (None, ""):
            resolved = resolve_path(requested_path)
            if resolved is None:
                return failure("The requested path is not part of this manuscript project.")
            paths = [resolved]
        else:
            paths = ordered_paths
        raw_limit = arguments.get("max_results", 12)
        if isinstance(raw_limit, bool) or not isinstance(raw_limit, int):
            return failure("max_results must be an integer.")
        limit = min(_AGENT_SEARCH_MAX_RESULTS, max(1, raw_limit))
        try:
            pattern = re.compile(re.escape(query), re.IGNORECASE)
        except re.error:
            return failure("The literal search query could not be compiled safely.")

        matches: list[dict[str, Any]] = []
        for path in paths:
            source = project_files[path]
            for match in pattern.finditer(source):
                snippet_start = max(0, match.start() - 320)
                snippet_end = min(len(source), match.end() + 320)
                snippet = source[snippet_start:snippet_end]
                matches.append(
                    {
                        "path": path,
                        "line": source.count("\n", 0, match.start()) + 1,
                        "start_line": source.count("\n", 0, snippet_start) + 1,
                        "end_line": source.count("\n", 0, snippet_end) + 1,
                        "match": match.group(0),
                        "snippet": snippet,
                    }
                )
                if len(matches) > limit:
                    break
            if len(matches) > limit:
                break
        truncated = len(matches) > limit
        if truncated:
            matches = matches[:limit]
        return AgentToolResult(
            output={
                "query": query,
                "matches": matches,
                "result_count": len(matches),
                "truncated": truncated,
            },
            summary=(
                f"Found {len(matches)} literal project match"
                f"{'es' if len(matches) != 1 else ''} for {query!r}."
            ),
        )

    def inspect_document_structure(_arguments: dict[str, Any]) -> AgentToolResult:
        report = _manuscript_structure_report(project_files)
        if structure_receipts is not None:
            structure_receipts.add("initial_structure")
        marker_count = int(report["marker_count"])
        return AgentToolResult(
            output=report,
            summary=(
                f"Inspected {len(report['sections'])} manuscript sections and found "
                f"{marker_count} template marker"
                f"{'s' if marker_count != 1 else ''}."
            ),
        )

    return (
        AgentTool(
            name="list_project_files",
            label="List manuscript files",
            description=(
                "List the manuscript's exact project paths, active file, line counts and sizes."
            ),
            input_schema={
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
            handler=list_project_files,
            max_calls=1,
            effect="read",
            preflight=lambda arguments: project_tool_preflight("list_project_files", arguments),
        ),
        AgentTool(
            name="read_file",
            label="Read manuscript source",
            description=(
                "Read an exact bounded line range from one listed project file. "
                "Use the returned raw content for exact edit anchors."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "path": {"type": "string", "minLength": 1, "maxLength": 1_000},
                    "start_line": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": _MAX_FILE,
                    },
                    "end_line": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": _MAX_FILE,
                    },
                },
                "required": ["path"],
                "additionalProperties": False,
            },
            handler=read_file,
            max_calls=32,
            effect="read",
            preflight=lambda arguments: project_tool_preflight("read_file", arguments),
        ),
        AgentTool(
            name="search_project",
            label="Search manuscript source",
            description=(
                "Search exact literal text across the manuscript or one listed path and "
                "return bounded source snippets with line locations."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "query": {"type": "string", "minLength": 1, "maxLength": 500},
                    "path": {"type": "string", "minLength": 1, "maxLength": 1_000},
                    "max_results": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": _AGENT_SEARCH_MAX_RESULTS,
                    },
                },
                "required": ["query"],
                "additionalProperties": False,
            },
            handler=search_project,
            max_calls=24,
            effect="read",
            preflight=lambda arguments: project_tool_preflight("search_project", arguments),
        ),
        AgentTool(
            name="inspect_document_structure",
            label="Inspect manuscript structure",
            description=(
                "Inventory LaTeX sections, empty sections and recognizable template or "
                "placeholder residue. Use this before a full-document rewrite or any "
                "request to remove boilerplate. Exact unique source anchors are included "
                "for the reported markers."
            ),
            input_schema={
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
            handler=inspect_document_structure,
            max_calls=1,
            effect="read",
            preflight=lambda arguments: project_tool_preflight(
                "inspect_document_structure", arguments
            ),
        ),
    )
