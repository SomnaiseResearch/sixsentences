"""State shared by the stages of one chat turn."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from sqlalchemy.orm import Session

from sixsentences_server.acquisition.service import Acquirer
from sixsentences_server.chat.discovery.constraints import PaperDiscoveryConstraints
from sixsentences_server.chat.types import ChatEventSink, ToolStep
from sixsentences_server.core.db import Run
from sixsentences_server.core.models import WorkRecord
from sixsentences_server.llm.pool import LLMPool


@dataclass(frozen=True)
class TurnRequest:
    """The arguments of one answer_question call after validation and defaults."""

    session: Session
    run: Run
    pool: LLMPool
    question: str
    context_size: int | None
    verify: bool
    allow_tools: bool
    acquirer: Acquirer | None
    selection: dict[str, Any] | None
    response_language: str
    assistant_preferences: dict[str, Any] | None
    event_sink: ChatEventSink | None
    delta_sink: Callable[[str], None] | None
    reasoning_sink: Callable[[str], None] | None
    stream_reset_sink: Callable[[], None] | None
    viewer_user_id: int | None
    web_search_public_data_confirmed: bool
    web_search_query: str | None
    web_search_notice_version: str | None


@dataclass(frozen=True)
class TurnContext:
    """What the setup of a turn derived from its request and run, read by later stages."""

    works: list[WorkRecord]
    history: str
    selection_note: str
    doc_context: list[tuple[str, int, str, list[str], int | None]]
    evidence_docs: dict[str, tuple[int, list[str]]]
    editable_resources: dict[str, list[dict[str, Any]]]
    discovery_request: str
    resolved_topic: str
    discovery_constraints: PaperDiscoveryConstraints
    coverage_research_receipts: list[ToolStep]
    existing_table_read_request: bool
    new_evidence_table_requested: bool
    explicit_paper_discovery: bool
    evidence_request: bool
