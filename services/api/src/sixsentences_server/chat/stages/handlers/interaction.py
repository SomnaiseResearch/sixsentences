"""Round handlers that hand the turn to the user: choices, forms and proposal cards."""

from sixsentences_server.agent.actions import (
    bind_workspace_actions,
    normalize_workspace_actions_for_request,
)
from sixsentences_server.chat.stages.state import (
    NEXT_ROUND,
    STOP_ROUNDS,
    RoundOutcome,
    ToolLoopState,
    ToolRound,
    TurnContext,
    TurnRequest,
)
from sixsentences_server.chat.tools.decision import _valid_questions
from sixsentences_server.chat.tools.steps import _persist_agent_work_update
from sixsentences_server.chat.turns import _chat_message_payload
from sixsentences_server.chat.types import ChatAnswer, ToolStep
from sixsentences_server.chat.ui import clarify_form, followups_form
from sixsentences_server.core.db import ChatMessageRow


def handle_suggest_followups(
    request: TurnRequest, context: TurnContext, state: ToolLoopState, tool_round: ToolRound
) -> RoundOutcome:
    """End the turn with follow-up choices; stop the rounds when fewer than two remain."""

    suggestions = [
        str(q).strip() for q in (tool_round.decision.get("questions") or []) if str(q).strip()
    ][:4]
    if len(suggestions) < 2:
        return STOP_ROUNDS
    step = ToolStep(
        tool="suggest_followups",
        query="",
        reason=tool_round.reason,
        results=[{"question": q} for q in suggestions],
    )
    resource = followups_form(suggestions, request.run.id)
    _persist_agent_work_update(
        request.session,
        request.run,
        stage="complete",
        label="Prepared the next research choices",
        items=["Turned the available paths into concrete follow up options"],
        completion_reason="The next useful step requires the user's choice.",
        iteration=tool_round.round_index + 1,
        event_sink=request.event_sink,
    )
    request.session.add(
        ChatMessageRow(
            org_id=request.run.org_id,
            run_id=request.run.id,
            role="tool",
            content="Suggested where to go next",
            payload=_chat_message_payload({**step.model_dump(), **resource.payload()}),
        )
    )
    request.session.commit()
    return RoundOutcome(
        "break",
        answer=ChatAnswer(
            answer="",
            citations=[],
            sources_considered=len(context.works + state.extra_works),
            tools_used=["suggest_followups"],
        ),
    )


def handle_start_search(
    request: TurnRequest, context: TurnContext, state: ToolLoopState, tool_round: ToolRound
) -> RoundOutcome:
    """Propose a systematic search as a card; go on with the rounds."""

    proposal_question = str(tool_round.decision.get("question", "")).strip() or request.question
    step = ToolStep(
        tool="start_search",
        query=proposal_question,
        reason=tool_round.reason,
        results=[
            {
                "question": proposal_question,
                "query": str(tool_round.decision.get("query", "")).strip(),
            }
        ],
    )
    state.steps.append(step)
    request.session.add(
        ChatMessageRow(
            org_id=request.run.org_id,
            run_id=request.run.id,
            role="tool",
            content=step.summary,
            payload=_chat_message_payload(
                {
                    **step.model_dump(),
                    "kind": "search_proposal",
                    "project_id": request.run.project_id,
                }
            ),
        )
    )
    request.session.commit()
    state.tools.pop("start_search", None)  # one proposal per turn
    return NEXT_ROUND  # the closing answer invites the click, never claims a start


def handle_workspace_action(
    request: TurnRequest, context: TurnContext, state: ToolLoopState, tool_round: ToolRound
) -> RoundOutcome:
    """Prepare the requested workspace destinations as confirmation cards; stop the rounds."""

    raw_proposals = tool_round.decision.get("proposals")
    if not isinstance(raw_proposals, list):
        legacy_proposal = tool_round.decision.get("proposal")
        raw_proposals = [legacy_proposal] if isinstance(legacy_proposal, dict) else []
    proposals = normalize_workspace_actions_for_request(
        raw_proposals,
        context.workspace_action_request or request.question,
    )
    if not proposals:
        return STOP_ROUNDS
    bound = bind_workspace_actions(
        proposals,
        project_id=request.run.project_id,
        source_type="research_chat",
        source_id=request.run.public_id,
        source_title=request.run.title or request.run.question,
        source_numeric_id=request.run.id,
        request=context.workspace_action_request or request.question,
        evidence_context="\n".join(
            f"[{work.id}] {work.title}\n{(work.abstract or '')[:700]}"
            for work in [*context.works, *state.extra_works][:12]
        ),
    )
    step = ToolStep(
        tool="workspace_action",
        query=str(bound[0].get("title") or bound[0].get("type") or ""),
        reason=tool_round.reason,
        results=bound,
    )
    state.steps.append(step)
    request.session.add(
        ChatMessageRow(
            org_id=request.run.org_id,
            run_id=request.run.id,
            role="tool",
            content=step.summary,
            payload=_chat_message_payload(
                {
                    **step.model_dump(),
                    "kind": "workspace_action",
                    "workspace_actions": bound,
                }
            ),
        )
    )
    request.session.commit()
    state.tools.pop("workspace_action", None)
    # One workspace_action call already contains every requested
    # destination and complete editable defaults. Continuing the tool
    # loop here lets the router ask a redundant clarification or
    # render an unrelated analytical chart after the useful handoff.
    return STOP_ROUNDS


def handle_clarify(
    request: TurnRequest, context: TurnContext, state: ToolLoopState, tool_round: ToolRound
) -> RoundOutcome:
    """End the turn with a clarification form; stop the rounds without valid questions."""

    questions = _valid_questions(tool_round.decision.get("questions"))
    if not questions:
        return STOP_ROUNDS
    step = ToolStep(tool="clarify", query="", reason=tool_round.reason, results=questions)
    resource = clarify_form(questions, request.run.id)
    _persist_agent_work_update(
        request.session,
        request.run,
        stage="complete",
        label="Paused for one necessary decision",
        items=["Prepared the smallest set of questions needed to continue safely"],
        completion_reason="The requested result would be ambiguous without this input.",
        iteration=tool_round.round_index + 1,
        event_sink=request.event_sink,
    )
    request.session.add(
        ChatMessageRow(
            org_id=request.run.org_id,
            run_id=request.run.id,
            role="tool",
            content=step.summary,
            payload=_chat_message_payload({**step.model_dump(), **resource.payload()}),
        )
    )
    request.session.commit()
    # the form IS the turn's output: the user's picks come back as the
    # next message, so there is no assistant answer to verify yet
    return RoundOutcome(
        "break",
        answer=ChatAnswer(
            answer="",
            citations=[],
            sources_considered=len(context.works + state.extra_works),
            tools_used=["clarify"],
        ),
    )
