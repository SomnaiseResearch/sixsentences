"""Live tool-step events, the observable research plan and allowed page reads."""

from collections.abc import Sequence
from typing import Any
from urllib.parse import urlparse

from sqlalchemy.orm import Session

from sixsentences_server.agent.events import safe_event_value
from sixsentences_server.chat.turns import _chat_message_payload
from sixsentences_server.chat.types import ChatEventSink, ToolStep, _emit_chat_event
from sixsentences_server.core.db import ChatMessageRow, Run
from sixsentences_server.core.net import is_public_http_url


def _start_tool_step_live(
    session: Session,
    run: Run,
    tool: str,
    query: str,
    reason: str,
    iteration: int,
    event_sink: ChatEventSink | None = None,
) -> ChatMessageRow:
    """Publish one running row before an expensive tool starts."""
    pending_step = ToolStep(
        tool=tool,
        query=query,
        reason=reason,
        status="running",
        iteration=iteration,
    )
    pending_row = ChatMessageRow(
        org_id=run.org_id,
        run_id=run.id,
        role="tool",
        content=pending_step.summary,
        payload=_chat_message_payload(
            {
                **pending_step.model_dump(),
                "tool": "agent_update",
                "target_tool": tool,
                "kind": "tool_lifecycle",
                "lifecycle": "started",
            }
        ),
    )
    session.add(pending_row)
    session.commit()
    _emit_chat_event(
        event_sink,
        "tool.started",
        {
            "message_id": pending_row.id,
            "tool": tool,
            "query": query,
            "reason": reason,
            "iteration": iteration,
            "label": pending_step.summary,
        },
    )
    return pending_row


def _finish_tool_step_live(
    session: Session,
    row: ChatMessageRow,
    step: ToolStep,
    *,
    iteration: int,
    extra_payload: dict[str, Any] | None = None,
    event_sink: ChatEventSink | None = None,
) -> None:
    """Append the tool's final card while preserving its visible start row."""
    step.iteration = iteration
    if step.status != "failed":
        step.status = (
            "failed"
            if step.results and all(result.get("error") for result in step.results)
            else "completed"
        )
    completed_row = ChatMessageRow(
        org_id=row.org_id,
        run_id=row.run_id,
        role="tool",
        content=step.summary,
        payload=_chat_message_payload(
            {
                **step.model_dump(),
                **(extra_payload or {}),
                "started_message_id": row.id,
            }
        ),
    )
    session.add(completed_row)
    session.commit()
    domains = sorted({str(result.get("domain")) for result in step.results if result.get("domain")})
    if step.tool == "web_search" and step.status == "completed" and step.results:
        live_label = (
            f"Reviewing {len(step.results)} web results"
            + (f" across {len(domains)} sources" if domains else "")
            + " and choosing the strongest pages"
        )
    elif step.tool == "read_webpage" and step.status == "completed":
        live_label = "Reconciling the page with the other evidence collected so far"
    elif step.tool == "find_papers" and step.results:
        live_label = f"Ranking {len(step.results)} academic matches for this question"
    else:
        live_label = f"{step.summary}. Deciding whether another evidence step is needed"
    _emit_chat_event(
        event_sink,
        "tool.failed" if step.status == "failed" else "tool.completed",
        {
            "message_id": completed_row.id,
            "started_message_id": row.id,
            "tool": step.tool,
            "query": step.query,
            "iteration": iteration,
            "status": step.status,
            "label": live_label,
            "result_count": len(step.results),
            "domains": domains[:6],
        },
    )


def _persist_agent_work_update(
    session: Session,
    run: Run,
    *,
    stage: str,
    label: str,
    items: Sequence[str] = (),
    reason: str = "",
    completion_reason: str = "",
    iteration: int | None = None,
    event_sink: ChatEventSink | None = None,
) -> None:
    """Persist a safe operational update without exposing hidden reasoning.

    These rows describe the observable plan, action order and stopping reason.
    They intentionally do not contain private chain of thought and do not count
    as research tools in the model's tool budget.
    """
    clean_items = [str(item).strip()[:240] for item in items if str(item).strip()][:8]
    result: dict[str, Any] = {
        "stage": stage,
        "items": clean_items,
    }
    if completion_reason.strip():
        result["completion_reason"] = completion_reason.strip()[:500]
    step = ToolStep(
        tool="agent_update",
        query=label.strip()[:180],
        reason=reason.strip()[:500],
        results=[result],
        status="completed",
        iteration=iteration,
    )
    row = ChatMessageRow(
        org_id=run.org_id,
        run_id=run.id,
        role="tool",
        content=step.summary,
        payload=_chat_message_payload({**step.model_dump(), "kind": "agent_work"}),
    )
    session.add(row)
    session.commit()
    _emit_chat_event(
        event_sink,
        "tool.completed",
        {
            "message_id": row.id,
            "tool": "agent_update",
            "query": step.query,
            "iteration": iteration,
            "status": "completed",
            "label": step.summary,
            "result_count": len(clean_items),
            "stage": stage,
        },
    )


def _research_plan_items(
    *,
    has_direct_urls: bool,
    library_inventory_request: bool,
    explicit_paper_discovery: bool,
    has_selection: bool,
    workspace_action_request: str | None,
) -> list[str]:
    """Build a concise observable plan from the user's requested outcome."""
    items: list[str] = []
    if has_selection:
        items.append("Inspect the marked passage in its document context")
    if has_direct_urls:
        items.append("Open the shared page and verify what it actually contains")
    if library_inventory_request:
        items.append("Inspect the matching papers in the private Library")
    elif explicit_paper_discovery:
        items.append("Formulate and run a focused scholarly search")
    else:
        items.append("Gather the strongest evidence already available for the request")
    items.append("Inspect the most relevant sources and reconcile conflicting evidence")
    if workspace_action_request:
        items.append("Prepare the requested editable workspace result for confirmation")
    items.append("Write the grounded answer and verify its cited claims")
    return list(dict.fromkeys(items))[:6]


def _allowed_read_webpage_urls(
    steps: Sequence[ToolStep],
    *,
    trusted_urls: Sequence[str] = (),
) -> set[str]:
    """Collect exact URLs the server has authorized for an agent page read."""

    allowed = {url.strip() for url in trusted_urls if url.strip()}
    for step in steps:
        if step.status == "failed":
            continue
        if step.tool == "read_webpage" and step.query.strip():
            # A prior successful direct read may have followed redirects. Both
            # the user-provided start URL and the checked final URL are safe to
            # revisit; neither grants the model permission to invent a URL.
            allowed.add(step.query.strip())
        if step.tool not in {"web_search", "read_webpage"}:
            continue
        for result in step.results:
            candidate = result.get("url")
            if isinstance(candidate, str) and candidate.strip() and not result.get("error"):
                allowed.add(candidate.strip())
                if step.tool == "read_webpage":
                    links = result.get("links")
                    if not isinstance(links, list):
                        continue
                    try:
                        origin = urlparse(candidate)
                    except ValueError:
                        continue
                    for link in links[:32]:
                        target = link.get("url") if isinstance(link, dict) else None
                        if not isinstance(target, str):
                            continue
                        try:
                            parsed = urlparse(target)
                        except ValueError:
                            continue
                        if (
                            (parsed.scheme, parsed.netloc) == (origin.scheme, origin.netloc)
                            and not parsed.query
                            and is_public_http_url(target, resolve=False)
                        ):
                            allowed.add(target)
    return allowed


def _publish_quick_answer_agent_event(
    session: Session,
    run: Run,
    event: dict[str, Any],
    *,
    event_sink: ChatEventSink | None,
) -> None:
    """Persist safe Runner updates in the existing Quick Answer timeline."""

    event_name = str(event.get("event") or "agent.update")
    if event_name.startswith("tool.") or event_name == "answer.completed":
        # Real tool rows and answer lifecycle events are already emitted by the
        # existing executors and synthesis stream. Duplicating them would make
        # one action look like two calls in the current UI.
        return
    public_event = safe_event_value(event)
    assert isinstance(public_event, dict)
    if (
        event_name == "checkpoint.completed"
        and public_event.get("tool") == "quick_answer.verify_completion"
    ):
        # This runner gathers evidence; the answer is synthesized afterwards.
        # Do not claim that the user's outcome is verified before an answer
        # has actually survived the separate synthesis/grounding path.
        public_event["label"] = "Evidence gathering finished"
        public_event["detail"] = "Preparing an answer from the collected sources."
    label = str(public_event.get("label") or "Research plan updated")[:500]
    detail = str(public_event.get("detail") or "")[:2_000]
    _emit_chat_event(
        event_sink,
        event_name,
        {
            key: value
            for key, value in public_event.items()
            if key not in {"event", "id", "created_at"}
        },
    )

    persist_names = {
        "plan.created",
        "agent.update",
        "checkpoint.progress",
        "checkpoint.failed",
        "checkpoint.completed",
        "context.compacted",
    }
    if event_name not in persist_names:
        return
    steps = public_event.get("steps")
    items = [str(item)[:240] for item in steps[:8]] if isinstance(steps, list) else []
    result = {
        "stage": (
            "plan"
            if event_name == "plan.created"
            else "complete"
            if event_name == "checkpoint.completed"
            else "checkpoint"
        ),
        "items": items,
        "agent_event": event_name,
        "detail": detail,
    }
    step = ToolStep(
        tool="agent_update",
        query=label,
        reason=detail,
        results=[result],
        status="completed",
    )
    session.add(
        ChatMessageRow(
            org_id=run.org_id,
            run_id=run.id,
            role="tool",
            content=step.summary,
            payload=_chat_message_payload(
                {
                    **step.model_dump(),
                    "kind": "agent_work",
                    "agent_event": public_event,
                }
            ),
        )
    )
    session.commit()
