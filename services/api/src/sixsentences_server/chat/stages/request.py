"""The first stage of a chat turn: check the call's arguments and settle their defaults."""

from collections.abc import Callable
from typing import Any

from sqlalchemy.orm import Session

from sixsentences_server.acquisition.service import Acquirer
from sixsentences_server.chat.intents import (
    _CONTEXTUAL_SELECTION_FOLLOWUP,
    _explicit_web_research_request,
)
from sixsentences_server.chat.public_web import (
    canonical_public_web_query,
    validate_public_web_notice_version,
    web_search_topic_required,
)
from sixsentences_server.chat.sources.reader import _latest_marked_selection
from sixsentences_server.chat.stages.state import TurnRequest
from sixsentences_server.chat.turns import _raise_if_chat_cancelled
from sixsentences_server.chat.types import ChatError, ChatEventSink
from sixsentences_server.config import get_settings
from sixsentences_server.core.db import Org, Run
from sixsentences_server.core.entitlements import check_capability
from sixsentences_server.core.locale import infer_response_language
from sixsentences_server.core.plans import Capability
from sixsentences_server.llm.models import ai_unavailable_message
from sixsentences_server.llm.pool import LLMPool


def validate_request(
    session: Session,
    run: Run,
    pool: LLMPool,
    question: str,
    *,
    context_size: int | None,
    verify: bool,
    allow_tools: bool,
    acquirer: Acquirer | None,
    selection: dict[str, Any] | None,
    response_language: str,
    assistant_preferences: dict[str, Any] | None,
    event_sink: ChatEventSink | None,
    delta_sink: Callable[[str], None] | None,
    reasoning_sink: Callable[[str], None] | None,
    stream_reset_sink: Callable[[], None] | None,
    viewer_user_id: int | None,
    web_search_public_data_confirmed: bool,
    web_search_query: str | None,
    web_search_notice_version: str | None,
) -> TurnRequest:
    """Check the arguments of answer_question and settle their defaults.

    Raises ChatError for a web search without confirmed public terms or topic, a workspace
    that is gone and a pool without a strong model; settles the response language and the
    passage marked in the reader.
    """

    _raise_if_chat_cancelled(pool)
    try:
        web_search_notice_version = validate_public_web_notice_version(web_search_notice_version)
    except ValueError as exc:
        raise ChatError(str(exc)) from exc
    if web_search_notice_version is not None and (
        not web_search_public_data_confirmed or web_search_query is None
    ):
        raise ChatError("Confirm the exact public search terms before declaring a notice.")
    if web_search_query is not None:
        if not web_search_public_data_confirmed or not _explicit_web_research_request(question):
            raise ChatError("Confirm the public search terms for this web-search request.")
        try:
            web_search_query = canonical_public_web_query(web_search_query)
        except ValueError as exc:
            raise ChatError(str(exc)) from exc
    elif (
        allow_tools
        and get_settings().websearch_enabled
        and web_search_public_data_confirmed
        and _explicit_web_research_request(question)
        and web_search_topic_required(question)
    ):
        raise ChatError("Name the public topic you want to search for.")
    if (
        allow_tools
        and get_settings().websearch_enabled
        and _explicit_web_research_request(question)
    ):
        # Recheck when work actually starts, including turns queued before a
        # downgrade. Exact URLs stay on the separately constrained reader path.
        org = session.get(Org, run.org_id, populate_existing=True)
        if org is None:
            raise ChatError("This workspace is no longer available.")
        check_capability(org, Capability.DEEP_REVIEW)
    response_language = infer_response_language(question, response_language)
    if not pool.has_strong():
        raise ChatError(ai_unavailable_message())

    if selection is None and _CONTEXTUAL_SELECTION_FOLLOWUP.search(question):
        selection = _latest_marked_selection(session, run.id)
    return TurnRequest(
        session=session,
        run=run,
        pool=pool,
        question=question,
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
