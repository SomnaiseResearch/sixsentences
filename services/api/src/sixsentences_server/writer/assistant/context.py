"""Prompt context of a Writer turn: the project, a local excerpt, the selection and evidence."""

import json
import re
from typing import Any

from sixsentences_server.core.models import WorkRecord
from sixsentences_server.writer.assistant.limits import (
    _LOCAL_PROJECT_MAX,
    _LOCAL_TARGET_AFTER,
    _LOCAL_TARGET_BEFORE,
    _MAX_FILE,
    _MAX_PROJECT,
)
from sixsentences_server.writer.interview_context import render_interview_evidence
from sixsentences_server.writer.selection import (
    writer_pdf_page_label,
    writer_selection_matching_quote,
)
from sixsentences_server.writer.survey_context import render_survey_evidence


def _visual_evidence_context(
    project_files: dict[str, str],
    works: list[WorkRecord],
    datasets: list[str] | None,
    interview_evidence: list[dict[str, Any]] | None,
    survey_evidence: list[dict[str, Any]] | None,
) -> str:
    """Provide exact evidence without artificial source line numbers."""

    parts = ["\n".join(project_files.values())[:20_000]]
    if datasets:
        parts.append("\n".join(datasets)[:20_000])
    if interview_evidence:
        parts.append(render_interview_evidence(interview_evidence)[:12_000])
    if survey_evidence:
        parts.append(render_survey_evidence(survey_evidence)[:12_000])
    if works:
        parts.append(
            "\n".join(f"{work.title}: {(work.abstract or '')[:600]}" for work in works[:20])
        )
    return "\n\n".join(part for part in parts if part.strip())


def _numbered(source: str) -> str:
    lines = source.splitlines()
    return "\n".join(f"{i:4d}| {line}" for i, line in enumerate(lines, start=1))


def _numbered_excerpt(source: str, start: int, end: int) -> str:
    """Render a bounded source excerpt while preserving original line numbers."""

    line_start = source.rfind("\n", 0, max(0, start)) + 1
    next_break = source.find("\n", min(len(source), end))
    line_end = len(source) if next_break < 0 else next_break
    first_line = source.count("\n", 0, line_start) + 1
    return "\n".join(
        f"{line_number:4d}| {line}"
        for line_number, line in enumerate(
            source[line_start:line_end].splitlines(),
            start=first_line,
        )
    )


def _approximate_quote_offset(source: str, quote: str) -> int | None:
    """Locate rendered PDF text in its LaTeX source without exact equality.

    PDF selections lose commands, braces and non-breaking spaces. Score small
    windows around distinctive selected words and accept only strong overlap,
    so a local rewrite can stay bounded without guessing at an unrelated
    passage.
    """

    words = [word.casefold() for word in re.findall(r"[^\W_]{3,}", quote, re.UNICODE)]
    if len(words) < 3:
        return None
    folded = source.casefold()
    best: tuple[float, int] | None = None
    for anchor in dict.fromkeys(words[:16]):
        for match in re.finditer(re.escape(anchor), folded):
            start = max(0, match.start() - 1_200)
            end = min(len(source), match.start() + 3_600)
            window_words = set(re.findall(r"[^\W_]{3,}", folded[start:end], re.UNICODE))
            overlap = sum(word in window_words for word in words[:24]) / min(len(words), 24)
            if best is None or overlap > best[0]:
                best = (overlap, match.start())
    return best[1] if best is not None and best[0] >= 0.6 else None


def _local_project_context(
    project_files: dict[str, str],
    active_path: str,
    selection: dict[str, Any] | None,
) -> list[str]:
    """Prefer the exact selected source region over an entire large project."""

    quote = writer_selection_matching_quote(selection)
    explicit_path = str((selection or {}).get("source_path") or (selection or {}).get("path") or "")
    candidates = [
        explicit_path,
        active_path,
        *sorted(project_files),
    ]
    ordered_paths = list(dict.fromkeys(path for path in candidates if path in project_files))
    target_path = ""
    target_offset: int | None = None
    if quote:
        for path in ordered_paths:
            source = project_files[path]
            offset = source.find(quote)
            if offset < 0:
                approximate = _approximate_quote_offset(source, quote)
                offset = approximate if approximate is not None else -1
            if offset >= 0:
                target_path = path
                target_offset = offset
                break
    if target_offset is None and explicit_path in project_files:
        try:
            selected_line = max(
                1,
                int((selection or {}).get("source_line") or (selection or {}).get("line") or 1),
            )
        except (TypeError, ValueError):
            selected_line = 1
        source = project_files[explicit_path]
        target_path = explicit_path
        target_offset = sum(len(line) + 1 for line in source.splitlines()[: selected_line - 1])

    if target_offset is not None:
        source = project_files[target_path]
        start = max(0, target_offset - _LOCAL_TARGET_BEFORE)
        end = min(len(source), target_offset + max(len(quote), 1) + _LOCAL_TARGET_AFTER)
        excerpts = [
            f"FILE: {target_path}"
            f"{' (ACTIVE)' if target_path == active_path else ''}"
            " (SELECTION REGION)\n"
            f"{_numbered_excerpt(source, start, end)}"
        ]
        if active_path != target_path and active_path in project_files:
            active = project_files[active_path][:_LOCAL_TARGET_BEFORE]
            excerpts.append(f"FILE: {active_path} (ACTIVE)\n{_numbered(active)}")
        return excerpts

    remaining = _LOCAL_PROJECT_MAX
    excerpts = []
    for path in ordered_paths:
        if remaining <= 0:
            break
        limit = min(14_000 if path == active_path else 4_000, remaining)
        source = project_files[path][:limit]
        remaining -= len(source)
        excerpts.append(
            f"FILE: {path}{' (ACTIVE)' if path == active_path else ''}\n{_numbered(source)}"
        )
    return excerpts


def local_writer_project_context_chars(
    project_files: dict[str, str],
    active_path: str,
    selection: dict[str, Any] | None,
) -> int:
    """Measure the exact bounded file excerpts rendered for usage accounting."""

    return len("\n\n".join(_local_project_context(project_files, active_path, selection)))


def writer_selection_prompt(
    selection: dict[str, Any] | None,
    active_path: str,
) -> str:
    """Render the exact bounded selection block sent to the Writer model."""

    if not selection:
        return ""
    quote = writer_selection_matching_quote(selection)
    if selection.get("kind") == "source":
        line = selection.get("line")
        line_end = selection.get("line_end")
        selection_path = str(selection.get("path") or active_path)
        return (
            f"HIGHLIGHTED SOURCE SELECTION IN {selection_path}"
            + (
                f" (lines {line}\u2013{line_end})"
                if line and line_end and line_end != line
                else (f" (near line {line})" if line else "")
            )
            + f":\n<selection>\n{quote}\n</selection>\n"
            "The user selected this text directly in the LaTeX source; "
            "target your edits at exactly this selection unless they ask "
            "for something broader."
        )
    source_hint = ""
    if selection.get("source_path") and selection.get("source_line"):
        source_hint = (
            " Server-verified SyncTeX source anchor: "
            f"{selection['source_path']}, near line {selection['source_line']}."
        )
    return (
        "HIGHLIGHTED PDF PASSAGE ("
        f"{writer_pdf_page_label(selection)}):\n"
        f"<selection>\n{quote}\n</selection>\n"
        + source_hint
        + "\nLocate the LaTeX source producing this passage before editing."
    )


def build_context(
    project_files: dict[str, str],
    active_path: str,
    citations: list[dict[str, Any]],
    assets: list[str],
    works: list[WorkRecord],
    compile_errors: list[dict[str, Any]] | None = None,
    compile_log: str | None = None,
    attachments: list[dict[str, Any]] | None = None,
    datasets: list[str] | None = None,
    interview_evidence: list[dict[str, Any]] | None = None,
    survey_evidence: list[dict[str, Any]] | None = None,
    include_research_context: bool = True,
    selection: dict[str, Any] | None = None,
    project_manifest_only: bool = False,
) -> str:
    rendered_files: list[str]
    if project_manifest_only:
        ordered_paths = [
            active_path,
            *sorted(path for path in project_files if path != active_path),
        ]
        manifest = [
            {
                "path": path,
                "active": path == active_path,
                "characters": len(project_files[path]),
                "lines": len(project_files[path].splitlines()) or 1,
            }
            for path in ordered_paths
            if path in project_files
        ]
        rendered_files = [json.dumps(manifest, ensure_ascii=False)]
    elif include_research_context:
        remaining = _MAX_PROJECT
        rendered_files = []
        ordered_paths = [
            active_path,
            *sorted(path for path in project_files if path != active_path),
        ]
        for path in ordered_paths:
            source = project_files.get(path)
            if source is None or remaining <= 0:
                continue
            excerpt = source[: min(_MAX_FILE, remaining)]
            remaining -= len(excerpt)
            rendered_files.append(
                f"FILE: {path}{' (ACTIVE)' if path == active_path else ''}\n{_numbered(excerpt)}"
            )
    else:
        rendered_files = _local_project_context(project_files, active_path, selection)
    project_heading = (
        "LATEX PROJECT MANIFEST (use the read-only project tools to inspect exact "
        "source before proposing edits):"
        if project_manifest_only
        else (
            "LATEX PROJECT (line-numbered by file; `find` strings must match the "
            "raw text WITHOUT the number prefix and every edit must name its FILE path):"
        )
    )
    parts = [project_heading, "\n\n".join(rendered_files)]
    if compile_errors:
        listed = "\n".join(
            f"- line {e.get('line') or '?'}: {e.get('message', '')}" for e in compile_errors[:10]
        )
        parts.append(
            "LATEST COMPILE FAILED. Errors:\n"
            f"{listed}\n" + (f"Log tail:\n{compile_log[-1200:]}" if compile_log else "")
        )
    if not include_research_context:
        parts.append(
            "LOCAL EDIT MODE: only the manuscript and selected passage are "
            "relevant to this turn. Do not add citations, evidence, data or "
            "assets that the user did not request."
        )
    elif citations:
        listed = "\n".join(
            f"- {c['key']}: {c['title']} ({c.get('year') or 'n.d.'})" for c in citations[:40]
        )
        parts.append(f"CITABLE INCLUDES (BibTeX keys):\n{listed}")
    else:
        parts.append("CITABLE INCLUDES: none linked yet — do not cite anything.")
    if include_research_context and assets:
        parts.append("UPLOADED FIGURES: " + ", ".join(assets[:20]))
    if include_research_context and attachments:
        if project_manifest_only:
            catalog = "\n".join(
                f"- source:{index}: {item.get('filename', '?')} "
                f"({len(str(item.get('text') or ''))} characters)"
                for index, item in enumerate(attachments, start=1)
            )
            parts.append(
                "LINKED USER-OWNED SOURCE CATALOG (use read_source or "
                f"search_evidence for passages):\n{catalog}"
            )
        else:
            excerpts = "\n\n".join(
                f"[{a.get('filename', '?')}]\n{str(a.get('text', ''))[:3000]}"
                for a in attachments[:3]
            )
            parts.append(
                "ATTACHED PDF DOCUMENTS / USER-OWNED SOURCE TEXT (each filename "
                "is paired with its citable BibTeX key in CITABLE INCLUDES):\n" + excerpts
            )
    if include_research_context and datasets:
        if project_manifest_only:
            parts.append(
                "LINKED DATASET CATALOG (use read_source or search_evidence for "
                "exact profiled values):\n"
                + "\n".join(
                    f"- dataset:{index}: {len(str(dataset))} characters"
                    for index, dataset in enumerate(datasets, start=1)
                )
            )
        else:
            parts.append("PRIMARY RESEARCH DATA (exact profiled values):\n" + "\n\n".join(datasets))
    if include_research_context and interview_evidence:
        if project_manifest_only:
            parts.append(
                "LINKED INTERVIEW CATALOG (use read_source or search_evidence for "
                "analysis and retrieved transcript passages):\n"
                + "\n".join(
                    f"- interview:{item.get('interview_id') or index}: "
                    f"{item.get('title') or 'Untitled interview'}; mode={item.get('mode')}"
                    for index, item in enumerate(interview_evidence, start=1)
                )
            )
        else:
            parts.append(
                "LINKED INTERVIEW EVIDENCE (source-separated qualitative evidence; "
                "transcript passages are bounded retrievals, not the full recording):\n"
                + render_interview_evidence(interview_evidence)
            )
    if include_research_context and survey_evidence:
        if project_manifest_only:
            parts.append(
                "LINKED SURVEY CATALOG (use read_source or search_evidence for "
                "instrument wording and descriptive results):\n"
                + "\n".join(
                    f"- survey:{item.get('survey_id') or index}: "
                    f"{item.get('title') or 'Untitled survey'}; mode={item.get('mode')}"
                    for index, item in enumerate(survey_evidence, start=1)
                )
            )
        else:
            parts.append(
                "LINKED SURVEY EVIDENCE (instrument structure plus exact descriptive "
                "results; response rows are bounded, de-identified retrievals):\n"
                + render_survey_evidence(survey_evidence)
            )
    if include_research_context and works:
        if project_manifest_only:
            paper_catalog_rows: list[str] = []
            for index, work in enumerate(works, start=1):
                citation_key = citations[index - 1].get("key") if index <= len(citations) else ""
                paper_catalog_rows.append(
                    f"- paper:{index}: {work.title}; citation_key={citation_key}; "
                    f"abstract_characters={len(work.abstract or '')}"
                )
            parts.append(
                "LINKED PAPER CATALOG (read or search the evidence before citing):\n"
                + "\n".join(paper_catalog_rows)
            )
        else:
            abstracts = "\n".join(
                f"[{w.id}] {w.title}: {(w.abstract or '')[:350]}" for w in works[:20]
            )
            parts.append(f"PAPER ABSTRACTS (background knowledge):\n{abstracts}")
    return "\n\n".join(parts)
