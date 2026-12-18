"""Manuscript structure: sections, boilerplate, requested targets and identity receipts."""

import re
from typing import Any

from sixsentences_server.writer.assistant.limits import MAX_WRITER_EDITS

_BOILERPLATE_SIGNALS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "placeholder",
        re.compile(r"\b(?:placeholder|platzhalter)\w*\b", re.IGNORECASE),
    ),
    (
        "template_title",
        re.compile(
            r"Conference Paper Title|Rewrite This Title with Your Claim|"
            r"Seminar Report:\s*Topic|Thesis Title|Talk Title|Poster Title|"
            r"A Systematic Literature Review of\s*\\ldots",
            re.IGNORECASE,
        ),
    ),
    (
        "template_identity",
        re.compile(
            r"Given (?:Name )?Surname|University Name|Institute, University|"
            r"dept\. name of organization|name of organization|"
            r"email address or ORCID|Matriculation no\.|Course Name|"
            r"Supervisor:\s*Prof|Second examiner:",
            re.IGNORECASE,
        ),
    ),
    (
        "instructional_prose",
        re.compile(
            r"Motivate the problem and preview the contribution|"
            r"This section grows out of your SixSentences|"
            r"The setup and objective, with equations numbered only when referenced|"
            r"Data, baselines, metrics and seeds in one paragraph|"
            r"states the takeaway, not the numbers|"
            r"The claim, the evidence for it, and the one open problem|"
            r"Open with the problem, not the field|"
            r"One honest paragraph on where the method fails|"
            r"Restate the claim, now backed by|"
            r"What the report covers, why the topic matters|"
            r"The concepts a fellow student needs to follow|"
            r"How the surveyed papers were selected|"
            r"What is settled, what is contested|"
            r"The one-paragraph answer to the question|"
            r"Start writing\.",
            re.IGNORECASE,
        ),
    ),
    (
        "dummy_result",
        re.compile(
            r"\bMetric A\b|\bMetric B\b|"
            r"(?:Baseline|Proposed|Ours)\s*&\s*(?:\\textbf\{)?0\.(?:71|79)|"
            r"three public benchmarks|primary metric from 0\.71 to 0\.79",
            re.IGNORECASE,
        ),
    ),
    (
        "template_guidance",
        re.compile(
            r"official IEEE conference skeleton|"
            r"live from your linked SixSentences|"
            r"keys from the Cite menu|"
            r"Paste the exported methods paragraph here|"
            r"Uploaded figures join every compile",
            re.IGNORECASE,
        ),
    ),
)
_STRONG_BOILERPLATE_KINDS = frozenset(
    {
        "template_title",
        "template_identity",
        "instructional_prose",
        "dummy_result",
        "template_guidance",
    }
)
_WRITER_TARGET_REQUEST_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("title", re.compile(r"\b(?:title|titel)\w*\b", re.IGNORECASE)),
    (
        "abstract",
        re.compile(r"\b(?:abstract|summary|zusammenfassung)\w*\b", re.IGNORECASE),
    ),
    (
        "introduction",
        re.compile(r"\b(?:introduction|intro|einleitung)\w*\b", re.IGNORECASE),
    ),
    (
        "background",
        re.compile(r"\b(?:background|related work|hintergrund)\w*\b", re.IGNORECASE),
    ),
    (
        "methods",
        re.compile(r"\b(?:method|methodology|methodik|methode)\w*\b", re.IGNORECASE),
    ),
    (
        "results",
        re.compile(r"\b(?:results|findings|ergebnisse|befunde)\w*\b", re.IGNORECASE),
    ),
    (
        "discussion",
        re.compile(r"\b(?:discussion|diskussion)\w*\b", re.IGNORECASE),
    ),
    (
        "conclusion",
        re.compile(r"\b(?:conclusion|fazit|schlussfolgerung)\w*\b", re.IGNORECASE),
    ),
)
_WRITER_SECTION_HEADING = re.compile(
    r"\\(?P<level>part|chapter|section|subsection|subsubsection)\*?"
    r"\s*(?:\[[^\]]*\])?\{(?P<title>[^{}]*)\}",
    re.IGNORECASE,
)
_WRITER_SECTION_LEVELS = {
    "part": 0,
    "chapter": 1,
    "section": 2,
    "subsection": 3,
    "subsubsection": 4,
}


def _source_anchor_around(source: str, start: int, end: int) -> str:
    """Return one exact bounded paragraph anchor around a structure marker."""

    block_start = source.rfind("\n\n", 0, start)
    block_start = 0 if block_start < 0 else block_start + 2
    block_end = source.find("\n\n", end)
    block_end = len(source) if block_end < 0 else block_end
    block = source[block_start:block_end]
    if 0 < len(block) <= 4_000 and source.count(block) == 1:
        return block
    line_start = source.rfind("\n", 0, start)
    line_start = 0 if line_start < 0 else line_start + 1
    line_end = source.find("\n", end)
    line_end = len(source) if line_end < 0 else line_end
    line = source[line_start:line_end]
    return line if 0 < len(line) <= 1_600 and source.count(line) == 1 else ""


def _without_latex_comments(value: str) -> str:
    """Remove LaTeX comments from a bounded section body for emptiness checks."""

    return "\n".join(line.split("%", 1)[0] for line in value.splitlines())


def _manuscript_structure_report(project_files: dict[str, str]) -> dict[str, Any]:
    """Inventory sections and recognizable template residue in exact source."""

    markers: list[dict[str, Any]] = []
    sections: list[dict[str, Any]] = []
    marker_keys: set[tuple[str, str, int]] = set()
    for path in sorted(project_files):
        suffix = path.rsplit(".", 1)[-1].casefold() if "." in path else ""
        if suffix not in {"tex", "latex", "ltx"}:
            continue
        source = project_files[path]
        headings = list(_WRITER_SECTION_HEADING.finditer(source))
        for index, heading in enumerate(headings):
            level = _WRITER_SECTION_LEVELS.get(heading.group("level").casefold(), 4)
            section_end = len(source)
            for following in headings[index + 1 :]:
                following_level = _WRITER_SECTION_LEVELS.get(
                    following.group("level").casefold(),
                    4,
                )
                if following_level <= level:
                    section_end = following.start()
                    break
            sections.append(
                {
                    "path": path,
                    "level": heading.group("level").casefold(),
                    "title": heading.group("title").strip(),
                    "line": source.count("\n", 0, heading.start()) + 1,
                }
            )
            body = source[heading.end() : section_end]
            content_boundary = re.search(
                r"\\(?:bibliographystyle|bibliography|appendix)\b|"
                r"\\end\{document\}",
                body,
                re.IGNORECASE,
            )
            if content_boundary is not None:
                body = body[: content_boundary.start()]
            if not _without_latex_comments(body).strip():
                key = (path, "empty_section", heading.start())
                marker_keys.add(key)
                markers.append(
                    {
                        "path": path,
                        "kind": "empty_section",
                        "line": source.count("\n", 0, heading.start()) + 1,
                        "match": heading.group(0),
                        "anchor": heading.group(0),
                    }
                )
        for kind, pattern in _BOILERPLATE_SIGNALS:
            for match in pattern.finditer(source):
                key = (path, kind, match.start())
                if key in marker_keys:
                    continue
                marker_keys.add(key)
                markers.append(
                    {
                        "path": path,
                        "kind": kind,
                        "line": source.count("\n", 0, match.start()) + 1,
                        "match": match.group(0)[:300],
                        "anchor": _source_anchor_around(
                            source,
                            match.start(),
                            match.end(),
                        ),
                    }
                )
    markers.sort(key=lambda item: (str(item["path"]), int(item["line"]), str(item["kind"])))
    strong_marker_count = sum(
        1 for marker in markers if marker["kind"] in _STRONG_BOILERPLATE_KINDS
    )
    return {
        # Generic words such as "placeholder" can be the legitimate subject of
        # a paper. Infer a template only from a known scaffold signal; explicit
        # cleanup requests still receive the complete marker inventory below.
        "template_like": strong_marker_count > 0,
        "strong_marker_count": strong_marker_count,
        "marker_count": len(markers),
        "markers": markers[:80],
        "sections": sections[:120],
    }


def _remaining_cleanup_markers(
    initial_report: dict[str, Any],
    current_report: dict[str, Any],
    *,
    strict_weak_cleanup: bool,
) -> list[dict[str, Any]]:
    """Return scaffold residue without banning newly authored domain terms."""

    current = [marker for marker in current_report.get("markers") or [] if isinstance(marker, dict)]
    if strict_weak_cleanup:
        return current
    initial_signatures = {
        (
            str(marker.get("path") or ""),
            str(marker.get("kind") or ""),
            str(marker.get("anchor") or marker.get("match") or ""),
        )
        for marker in initial_report.get("markers") or []
        if isinstance(marker, dict)
    }
    return [
        marker
        for marker in current
        if str(marker.get("kind") or "") in _STRONG_BOILERPLATE_KINDS
        or (
            str(marker.get("path") or ""),
            str(marker.get("kind") or ""),
            str(marker.get("anchor") or marker.get("match") or ""),
        )
        in initial_signatures
    ]


def _writer_target_names(value: str) -> set[str]:
    """Return manuscript targets explicitly named by text or a project path."""

    return {name for name, pattern in _WRITER_TARGET_REQUEST_PATTERNS if pattern.search(value)}


def _writer_target_ranges(source: str, path: str) -> dict[str, list[tuple[int, int]]]:
    """Locate bounded title, abstract and section blocks in one LaTeX file."""

    ranges: dict[str, list[tuple[int, int]]] = {}
    for target in _writer_target_names(path.replace("/", " ").replace("_", " ")):
        ranges.setdefault(target, []).append((0, len(source)))
    for match in re.finditer(r"\\title(?:\[[^\]]*\])?\{", source, re.IGNORECASE):
        line_end = source.find("\n", match.start())
        ranges.setdefault("title", []).append(
            (match.start(), len(source) if line_end < 0 else line_end)
        )
    for match in re.finditer(
        r"\\begin\{abstract\}(?P<body>.*?)\\end\{abstract\}",
        source,
        re.IGNORECASE | re.DOTALL,
    ):
        ranges.setdefault("abstract", []).append((match.start(), match.end()))
    headings = list(_WRITER_SECTION_HEADING.finditer(source))
    for index, heading in enumerate(headings):
        level = _WRITER_SECTION_LEVELS.get(heading.group("level").casefold(), 4)
        end = len(source)
        for following in headings[index + 1 :]:
            following_level = _WRITER_SECTION_LEVELS.get(
                following.group("level").casefold(),
                4,
            )
            if following_level <= level:
                end = following.start()
                break
        for target in _writer_target_names(heading.group("title")):
            ranges.setdefault(target, []).append((heading.start(), end))
    return ranges


def _writer_edit_target_coverage(
    edits: list[dict[str, Any]],
    project_files: dict[str, str],
) -> set[str]:
    """Project applicable edits and return the manuscript targets they touch."""

    covered: set[str] = set()
    projected = dict(project_files)
    for edit in edits:
        if edit.get("applicable") is not True:
            continue
        path = str(edit.get("path") or "")
        find = str(edit.get("find") or "")
        replacement = str(edit.get("replace") or "")
        source = projected.get(path)
        if source is None or not find or source.count(find) != 1:
            continue
        start = source.find(find)
        end = start + len(find)
        for target, target_ranges in _writer_target_ranges(source, path).items():
            if any(
                start < target_end and end > target_start
                for target_start, target_end in target_ranges
            ):
                covered.add(target)
        if re.search(r"\\title(?:\[[^\]]*\])?\{", replacement, re.IGNORECASE):
            covered.add("title")
        if re.search(r"\\begin\{abstract\}", replacement, re.IGNORECASE):
            covered.add("abstract")
        for heading in _WRITER_SECTION_HEADING.finditer(replacement):
            covered.update(_writer_target_names(heading.group("title")))
        projected[path] = source.replace(find, replacement, 1)
    return covered


def _writer_identity_receipts(
    raw_edits: Any,
    *,
    project_files: dict[str, str],
    active_path: str,
    message: str,
    selection: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Verify exact no-change anchors within a source-backed requested scope.

    Identity proves only that the proposal equals existing text, not that every
    semantic requirement was satisfied. Unknown targets remain unverified.
    """

    if not isinstance(raw_edits, list) or not 1 <= len(raw_edits) <= MAX_WRITER_EDITS:
        return []
    named_paths = set(re.findall(r"(?<![\w/])[\w./-]{1,200}\.(?:tex|latex|ltx)\b", message))
    if named_paths - project_files.keys():
        return []
    targets: list[tuple[str, int, int]] = []
    if selection and selection.get("kind") == "source":
        path = str(selection.get("path") or active_path)
        quote = selection.get("quote")
        source = project_files.get(path)
        if isinstance(quote, str) and quote and source is not None and source.count(quote) == 1:
            start = source.index(quote)
            targets.append((path, start, start + len(quote)))
    # Match actual headings from the owned project rather than expanding the
    # general mutation/intent parser. Merely naming a nonexistent section is
    # not sufficient to prove a no-op target.
    for path, source in project_files.items():
        if named_paths and path not in named_paths:
            continue
        headings = list(_WRITER_SECTION_HEADING.finditer(source))
        for index, heading in enumerate(headings):
            title = heading.group("title").strip()
            if not title or not re.search(r"(?<!\w)" + re.escape(title) + r"(?!\w)", message, re.I):
                continue
            end = len(source)
            level = _WRITER_SECTION_LEVELS.get(heading.group("level").casefold(), 4)
            for following in headings[index + 1 :]:
                if _WRITER_SECTION_LEVELS.get(following.group("level").casefold(), 4) <= level:
                    end = following.start()
                    break
            targets.append((path, heading.start(), end))
    if not targets:
        return []
    receipts: list[dict[str, Any]] = []
    covered: set[int] = set()
    for item in raw_edits:
        if not isinstance(item, dict):
            return []
        raw_path, find, replacement = (
            item.get("path"),
            item.get("find"),
            item.get("replace"),
        )
        if not isinstance(raw_path, str) or not isinstance(find, str) or not find:
            return []
        path = raw_path
        source = project_files.get(path)
        if (
            source is None
            or replacement != find
            or source.count(find) != 1
            or (named_paths and path not in named_paths)
        ):
            return []
        start, end = source.index(find), source.index(find) + len(find)
        matching = {
            index
            for index, (target_path, target_start, target_end) in enumerate(targets)
            if path == target_path and start >= target_start and end <= target_end
        }
        if not matching:
            return []
        covered.update(matching)
        receipts.append({"path": path, "find": find, "replace": find})
    if len(covered) != len(targets):
        return []
    known_targets = _writer_target_names(message)
    if known_targets and not known_targets.issubset(
        _writer_edit_target_coverage(
            [{**receipt, "applicable": True} for receipt in receipts], project_files
        )
    ):
        return []
    return receipts
