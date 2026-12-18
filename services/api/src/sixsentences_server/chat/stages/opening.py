"""The opening of a chat turn: spend attribution, the stored user message, shared URLs."""

from typing import Any

from sixsentences_server.chat.limits import HISTORY_TURNS
from sixsentences_server.chat.sources.context import _history, _render_prior_research_receipts
from sixsentences_server.chat.sources.works import _attach_discovered_works, _work_from_shared_url
from sixsentences_server.chat.stages.state import ToolLoopState, TurnContext, TurnRequest
from sixsentences_server.chat.tools.catalog import _enable_work_tools
from sixsentences_server.chat.tools.execution import _execute_tool_live
from sixsentences_server.chat.turns import _chat_message_payload, _raise_if_chat_cancelled
from sixsentences_server.chat.types import _emit_chat_event
from sixsentences_server.chat.work_ids import _URL_IN_MESSAGE
from sixsentences_server.core.db import ChatMessageRow, LLMCallRow
from sixsentences_server.core.entitlements import record_with_policy
from sixsentences_server.llm.base import LLMUsage


def open_turn(request: TurnRequest, context: TurnContext) -> str:
    """Attribute the turn's spend, store and publish the user message; return the history.

    The history is the conversation before this turn, with the receipts of earlier research.
    """

    _install_usage_sink(request)
    history = _history(
        request.session,
        request.run.id,
        HISTORY_TURNS,
        pool=request.pool,
        current_request=request.question,
    )  # before this turn's rows
    if receipt_context := _render_prior_research_receipts(context.coverage_research_receipts):
        history = "\n\n".join(part for part in (history, receipt_context) if part)
    user_payload: dict[str, Any] | None = (
        {"selection": context.selection_payload} if context.selection_payload else None
    )
    if context.explicit_web_research and request.web_search_public_data_confirmed:
        user_payload = {
            **(user_payload or {}),
            "web_search_public_data_confirmed": True,
        }
        if request.web_search_query is not None:
            user_payload["web_search_query"] = request.web_search_query
        if request.web_search_notice_version is not None:
            user_payload["web_search_notice_version"] = request.web_search_notice_version
    request.session.add(
        ChatMessageRow(
            org_id=request.run.org_id,
            run_id=request.run.id,
            role="user",
            content=request.question,
            payload=_chat_message_payload(user_payload),
        )
    )
    # Publish the turn immediately. The UI polls this thread while the model
    # works, so the user message and every following tool step become visible
    # in real time instead of appearing as one block after the answer.
    request.session.commit()  # chronological ids: user -> tool steps -> assistant
    _emit_chat_event(
        request.event_sink,
        "turn.started",
        {
            "question": request.question,
            "label": "Understanding the request and mapping the evidence path",
        },
    )
    return history


def _install_usage_sink(request: TurnRequest) -> None:
    """Attribute the chat's model spend to this run (shown in /runs/{id}/usage)."""

    def _sink(usage: LLMUsage) -> None:
        failure = record_with_policy(request.session, request.run.org_id, spend_usd=usage.cost_usd)
        request.session.add(
            LLMCallRow(
                org_id=request.run.org_id,
                run_id=request.run.id,
                task=usage.task,
                provider=usage.provider,
                model=usage.model,
                input_tokens=usage.input_tokens,
                output_tokens=usage.output_tokens,
                cost_usd=usage.cost_usd,
                cost_source=usage.cost_source,
                duration_ms=usage.duration_ms,
            )
        )
        if failure is not None:
            raise failure

    # API actions already install the central idempotent cost sink. Preserve
    # that attribution instead of replacing its action id with a legacy
    # run-only row. The CLI path has no surrounding action and still receives
    # the local audit sink.
    if request.pool.on_usage is None:
        request.pool.on_usage = _sink


def read_shared_urls(request: TurnRequest, context: TurnContext, state: ToolLoopState) -> list[str]:
    """Read the first two URLs of the question before any routing; return them.

    A URL supplied by the user is an instruction to inspect that exact page, not merely a
    hint for a search query, so this runs deterministically, also in later turns and with
    terse prompts.
    """

    direct_urls = [url.rstrip(".,);]") for url in _URL_IN_MESSAGE.findall(request.question)][:2]
    for direct_url in direct_urls:
        _raise_if_chat_cancelled(request.pool)
        step, found = _execute_tool_live(
            request.session,
            request.run,
            "read_webpage",
            direct_url,
            "the user shared this page and its contents matter",
            len(state.steps) + 1,
            request.event_sink,
            allowed_read_urls={direct_url},
        )
        state.steps.append(step)
        state.extra_works.extend(found)
        _attach_discovered_works(
            request.session,
            request.run,
            found,
            source="shared-url-chat",
        )
        if found:
            _enable_work_tools(state.tools)
        if resolved := _work_from_shared_url(direct_url):
            _attach_discovered_works(
                request.session,
                request.run,
                [resolved],
                source="shared-url-chat",
            )
            _enable_work_tools(state.tools)
            if resolved.id not in {work.id for work in context.works + state.extra_works}:
                state.extra_works.append(resolved)
        _raise_if_chat_cancelled(request.pool)
    return direct_urls
