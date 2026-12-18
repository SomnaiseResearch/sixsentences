"""State shared by the stages of one chat turn."""

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal

from sqlalchemy.orm import Session

from sixsentences_server.acquisition.service import Acquirer
from sixsentences_server.chat.discovery.constraints import PaperDiscoveryConstraints
from sixsentences_server.chat.types import ChatAnswer, ChatEventSink, ToolStep
from sixsentences_server.connectors.websearch import WebSearchCallBudget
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
    """What the setup of a turn derived from its request and run, read by later stages.

    None of these values changes after the setup; the tool menu, which the tool rounds
    narrow, is kept apart.
    """

    selection_note: str
    selection_payload: dict[str, Any] | None
    routing_note: str
    discovery_request: str
    resolved_topic: str
    works: list[WorkRecord]
    doc_context: list[tuple[str, int, str, list[str], int | None]]
    evidence_docs: dict[str, tuple[int, list[str]]]
    stored_doc_work_ids: list[str]
    editable_resources: dict[str, list[dict[str, Any]]]
    existing_table_read_request: bool
    explicit_table_mutation: bool
    explicit_annotation_mutation: bool
    new_evidence_table_requested: bool
    workspace_action_request: str | None
    workspace_action_types: set[str]
    library_inventory_request: bool
    discovery_constraints: PaperDiscoveryConstraints
    explicit_paper_discovery: bool
    explicit_web_research: bool
    agentic_paper_discovery: bool
    substantive_research_refinement: bool
    coverage_research_receipts: list[ToolStep]


@dataclass
class ToolLoopState:
    """What the tool rounds of one turn accumulate.

    The steps taken, the works they found, the tool menu the rounds narrow, the web search
    budget they spend and the decisions already made. The only mutable stage state.
    """

    steps: list[ToolStep]
    extra_works: list[WorkRecord]
    tools: dict[str, str]
    web_search_budget: WebSearchCallBudget
    deferred_tool_decision: dict[str, Any] | None = None
    executed_tool_decisions: set[str] = field(default_factory=set)
    recovered_paper_actions: set[tuple[str, str]] = field(default_factory=set)
    workspace_proposal_attempted: bool = False


@dataclass(frozen=True)
class ToolPlan:
    """How the turn may use tools: its call limits and what kind of request it is."""

    base_tool_calls: int
    hard_tool_limit: int
    special_tool_request: bool
    evidence_request: bool


@dataclass(frozen=True)
class ToolRound:
    """One tool round: its index, the router's decision, the chosen tool and its reason."""

    round_index: int
    decision: dict[str, Any]
    tool: str
    reason: str


@dataclass(frozen=True)
class RoundOutcome:
    """How a tool round ends.

    NEXT is what the tool loop does after the round; an ANSWER ends the turn with it.
    """

    next: Literal["continue", "break"]
    answer: ChatAnswer | None = None


NEXT_ROUND = RoundOutcome("continue")
STOP_ROUNDS = RoundOutcome("break")
