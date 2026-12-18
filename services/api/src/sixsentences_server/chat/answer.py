"""Grounded question-answering over a run's retrieved works.

This is the product's "evidence layer": a user asks a question about the
results and the model answers using ONLY the run's corpus works, citing them by
their canonical id. It is the same anti-hallucination stance as the rest of the
system (VISION.md #1/#6): the model is a reader over a closed source set, never
a knowledge source. The prompt forces citation-by-id and permits abstention;
the response is post-filtered so reported citations are real work ids that were
actually in the context.
"""

from collections.abc import Callable
from typing import Any

from sqlalchemy.orm import Session

from sixsentences_server.acquisition.service import Acquirer
from sixsentences_server.chat.limits import (
    WEB_SEARCH_MAX,
)
from sixsentences_server.chat.stages.context import gather_context
from sixsentences_server.chat.stages.finish import finish_turn
from sixsentences_server.chat.stages.opening import open_turn, read_shared_urls
from sixsentences_server.chat.stages.planning import (
    count_tool_rounds,
    plan_tools,
    research_before_rounds,
)
from sixsentences_server.chat.stages.request import validate_request
from sixsentences_server.chat.stages.rounds import run_tool_rounds
from sixsentences_server.chat.stages.state import ToolLoopState
from sixsentences_server.chat.types import (
    ChatAnswer,
    ChatEventSink,
)
from sixsentences_server.connectors.websearch import (
    WebSearchCallBudget,
)
from sixsentences_server.core.db import Run
from sixsentences_server.llm.pool import LLMPool


def answer_question(
    session: Session,
    run: Run,
    pool: LLMPool,
    question: str,
    *,
    context_size: int | None = None,  # None = adaptive (the default)
    verify: bool = True,
    allow_tools: bool = True,
    acquirer: Acquirer | None = None,  # injected in tests; default = live OA service
    selection: dict[str, Any] | None = None,  # a passage marked in the reader
    response_language: str = "en",
    assistant_preferences: dict[str, Any] | None = None,
    event_sink: ChatEventSink | None = None,
    delta_sink: Callable[[str], None] | None = None,
    reasoning_sink: Callable[[str], None] | None = None,
    stream_reset_sink: Callable[[], None] | None = None,
    viewer_user_id: int | None = None,
    web_search_public_data_confirmed: bool = False,
    web_search_query: str | None = None,
    web_search_notice_version: str | None = None,
) -> ChatAnswer:
    request = validate_request(
        session,
        run,
        pool,
        question,
        context_size=context_size,
        verify=verify,
        allow_tools=allow_tools,
        acquirer=acquirer,
        selection=selection,
        response_language=response_language,
        assistant_preferences=assistant_preferences,
        event_sink=event_sink,
        delta_sink=delta_sink,
        reasoning_sink=reasoning_sink,
        stream_reset_sink=stream_reset_sink,
        viewer_user_id=viewer_user_id,
        web_search_public_data_confirmed=web_search_public_data_confirmed,
        web_search_query=web_search_query,
        web_search_notice_version=web_search_notice_version,
    )
    context, tools = gather_context(request)

    history = open_turn(request, context)

    # agentic loop: the model may route through tools before answering; every
    # step is persisted as a role="tool" message so the UI can show the work.
    # "What can you do" is about the product, never the literature: it skips
    # the tools entirely and answers from the self-knowledge section.
    state = ToolLoopState(
        steps=[],
        web_search_budget=WebSearchCallBudget(limit=WEB_SEARCH_MAX),
        extra_works=[],
        tools=tools,
    )
    direct_urls = read_shared_urls(request, context, state)
    plan = plan_tools(request, context, state)
    consumed_research_tools = research_before_rounds(
        request, context, history, state, direct_urls, plan
    )
    tool_rounds = count_tool_rounds(request, state, plan, consumed_research_tools)
    ended = run_tool_rounds(request, context, history, state, plan, direct_urls, tool_rounds)
    if ended is not None:
        return ended

    return finish_turn(
        request, context, history, plan.evidence_request, state.steps, state.extra_works
    )
