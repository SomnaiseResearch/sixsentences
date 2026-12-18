"""Chat errors, live events and the records a chat turn produces."""

from collections.abc import Callable
from typing import Any

from pydantic import BaseModel, Field

from sixsentences_server.chat.sources.web_pages import _page_domain


class ChatError(RuntimeError):
    pass


ChatEventSink = Callable[[str, dict[str, Any]], None]


def _emit_chat_event(
    sink: ChatEventSink | None,
    event: str,
    payload: dict[str, Any],
) -> None:
    """Live UI events are best-effort and may never break the research turn."""
    if sink is None:
        return
    try:
        sink(event, payload)
    except Exception:  # noqa: BLE001 - a closed stream must not cancel the answer
        return


class ToolStep(BaseModel):
    """One executed tool call, persisted as a role='tool' chat message."""

    tool: str
    query: str
    reason: str = ""
    results: list[dict[str, Any]] = Field(default_factory=list)
    status: str = "completed"  # running | completed | failed
    iteration: int | None = None

    @property
    def summary(self) -> str:
        if self.tool == "agent_update":
            if self.status == "running":
                return self.query or "Planning the research path"
            return self.query or "Research path updated"
        if self.status == "running":
            if self.tool == "read_webpage":
                return f"Reading {_page_domain(self.query) or 'the page'}"
            if self.tool == "verify_claim":
                return f'Checking evidence for "{self.query[:72]}"'
            if self.tool == "show_paper":
                return "Locating and reading the paper"
            if self.tool == "read_paper":
                return "Retrieving and reading the paper's full text"
            if self.tool == "save_paper":
                return "Saving the paper to your Library"
            if self.tool == "search_in_document":
                return f'Searching attached papers for "{self.query[:68]}"'
            if self.tool == "search_library":
                return (
                    f'Searching your Library for "{self.query[:68]}"'
                    if self.query
                    else "Reading your Library"
                )
            if self.tool == "extract_data":
                return "Extracting comparable evidence across papers"
            if self.tool == "edit_table":
                return "Applying the requested table changes"
            if self.tool == "edit_pdf_comment":
                return "Updating the requested PDF comment"
            if self.tool == "translate_passage":
                return f"Translating the selected passage to {self.query[:40]}"
            if self.tool == "cite":
                return "Checking the paper's citation metadata"
            if self.tool == "compare_papers":
                return "Bringing the selected papers into one comparison"
            if self.tool == "recall_history":
                return "Searching your earlier research activity"
            if self.tool == "show_chart":
                return "Building a visual summary from the run"
            target = "the web" if self.tool == "web_search" else "scholarly sources"
            return f'Searching {target} for "{self.query[:80]}"'
        if self.status == "failed" and self.tool in {
            "author_lookup",
            "citation_graph",
            "find_papers",
            "web_search",
        }:
            return "The research source was temporarily unavailable"
        if self.tool == "show_chart":
            label = self.query.replace("_", " ")
            return f"Rendered the {label} chart"
        if self.tool == "edit_table":
            return (
                "Updated the research table"
                if self.status != "failed"
                else "Could not update the research table"
            )
        if self.tool == "edit_pdf_comment":
            return (
                "Updated the PDF comments"
                if self.status != "failed"
                else "Could not update the PDF comments"
            )
        if self.tool == "make_table":
            return "Rendered the table"
        if self.tool == "clarify":
            return "Asked you to clarify"
        if self.tool == "suggest_followups":
            return "Suggested where to go next"
        if self.tool == "read_paper":
            if self.results and self.results[0].get("error"):
                return "Tried to read the paper's full text"
            title = str(self.results[0].get("title", self.query)) if self.results else self.query
            return f"Read {title[:70]}"
        if self.tool == "cite":
            title = str(self.results[0].get("title", self.query)) if self.results else self.query
            return f"Prepared the citation for {title[:60]}"
        if self.tool == "show_paper":
            if self.results and self.results[0].get("error"):
                return "Tried to open the paper"
            title = str(self.results[0].get("title", self.query)) if self.results else self.query
            count = len(self.results[0].get("highlights", [])) if self.results else 0
            marks = f" with {count} highlight{'s' if count != 1 else ''}" if count else ""
            return f"Opened {title[:56]}{marks}"
        if self.tool == "save_paper":
            if self.results and self.results[0].get("error"):
                return "Tried to save the paper to the Library"
            title = str(self.results[0].get("title", self.query)) if self.results else self.query
            return f"Saved {title[:52]} to the Library"
        if self.tool == "read_webpage":
            if self.results and self.results[0].get("error"):
                return "Tried to open a page"
            domain = str(self.results[0].get("domain", "")) if self.results else ""
            return f"Read {domain or 'the page'}"
        if self.tool == "citation_graph":
            direction = self.query.partition(":")[0]
            return (
                "Looked up what builds on the paper"
                if direction == "cites"
                else "Looked up what the paper builds on"
            )
        if self.tool == "author_lookup":
            return f"Looked up {self.query[:60]}"
        if self.tool == "search_in_document":
            hits = len(self.results)
            found = f"{hits} passage{'s' if hits != 1 else ''}" if hits else "no matches"
            return f'Searched the paper for "{self.query[:50]}" ({found})'
        if self.tool == "search_library":
            count = len(self.results)
            scope = f' for "{self.query[:50]}"' if self.query else ""
            return f"Searched your Library{scope} ({count} paper{'s' if count != 1 else ''})"
        if self.tool == "recall_history":
            return "Recalled your earlier searches"
        if self.tool == "export_works":
            fmt = str(self.results[0].get("format", self.query)) if self.results else self.query
            return f"Prepared the {fmt.upper()} export"
        if self.tool == "compare_papers":
            return f"Pulled {len(self.results)} papers side by side"
        if self.tool == "extract_data":
            if self.status == "failed" or (
                self.results and isinstance(self.results[0], dict) and self.results[0].get("error")
            ):
                return "Could not build a grounded comparison table"
            rows = self.results[0].get("rows", []) if self.results else []
            return f"Extracted a table of {len(rows)} paper{'s' if len(rows) != 1 else ''}"
        if self.tool == "translate_passage":
            lang = self.results[0].get("target_language", "") if self.results else ""
            return f"Translated a passage to {lang}" if lang else "Translated a passage"
        if self.tool == "start_search":
            return "Proposed a systematic search"
        if self.tool == "workspace_action":
            return "Prepared the workspace action"
        if self.tool == "verify_claim":
            verdict = str(self.results[0].get("verdict", "insufficient")) if self.results else ""
            return f"Verified the claim ({verdict})"
        target = "the web" if self.tool == "web_search" else "scholarly sources"
        return f'Searched {target} for "{self.query}"'


class Citation(BaseModel):
    id: str
    title: str


class ClaimCheck(BaseModel):
    claim: str
    support: str  # supported | unsupported | neutral
    evidence_ids: list[str]


class ChatAnswer(BaseModel):
    answer: str
    reasoning: str | None = None
    citations: list[Citation]
    sources_considered: int
    tools_used: list[str] = Field(default_factory=list)  # agentic steps taken
    # verified passage references into attached papers: the UI renders them
    # as clickable chips that open the reader on that page
    evidence: list[dict[str, Any]] = Field(default_factory=list)
    # claim-support firewall: each cited sentence checked for entailment
    claims_checked: int = 0
    claims_supported: int = 0
    claims_flagged: int = 0  # unsupported or neutral — trust these less
    claim_checks: list[ClaimCheck] = Field(default_factory=list)
