"""Public chat API, re-exported from the domain modules that define it.

Code inside this repository imports from the defining modules; this module keeps
the historical import path working for code outside it.
"""

from sixsentences_server.chat.answer import answer_question
from sixsentences_server.chat.discovery.constraints import (
    paper_discovery_constraints,
    paper_discovery_satisfying_works,
)
from sixsentences_server.chat.discovery.routing import (
    paper_discovery_followup_query,
    paper_discovery_has_clear_match,
)
from sixsentences_server.chat.discovery.topics import explicit_paper_discovery_request
from sixsentences_server.chat.editing.annotation import annotation_cost
from sixsentences_server.chat.editing.tables import table_extraction_cost, table_output_chars
from sixsentences_server.chat.intents import explicit_web_research_request
from sixsentences_server.chat.limits import RESEARCH_SEARCH_MAX, RESEARCH_SEARCH_MIN, WEB_SEARCH_MAX
from sixsentences_server.chat.output.summaries import chat_history, summarize_completed_run
from sixsentences_server.chat.public_web import (
    canonical_public_web_query,
    validate_public_web_notice_version,
    web_search_topic_required,
)
from sixsentences_server.chat.sources.web_pages import web_citation_payload
from sixsentences_server.chat.turns import chat_turn_scope
from sixsentences_server.chat.types import ChatAnswer, ChatError, ToolStep

__all__ = [
    "annotation_cost",
    "answer_question",
    "canonical_public_web_query",
    "chat_history",
    "chat_turn_scope",
    "ChatAnswer",
    "ChatError",
    "explicit_paper_discovery_request",
    "explicit_web_research_request",
    "paper_discovery_constraints",
    "paper_discovery_followup_query",
    "paper_discovery_has_clear_match",
    "paper_discovery_satisfying_works",
    "RESEARCH_SEARCH_MAX",
    "RESEARCH_SEARCH_MIN",
    "summarize_completed_run",
    "table_extraction_cost",
    "table_output_chars",
    "ToolStep",
    "validate_public_web_notice_version",
    "web_citation_payload",
    "WEB_SEARCH_MAX",
    "web_search_topic_required",
]
