"""Round handlers that gather evidence: claim checks, passages, Library, history."""

from sixsentences_server.chat.output.claims import _verify_claim_step
from sixsentences_server.chat.stages.state import (
    NEXT_ROUND,
    STOP_ROUNDS,
    RoundOutcome,
    ToolLoopState,
    ToolRound,
    TurnContext,
    TurnRequest,
)
from sixsentences_server.chat.tools.search import (
    _recall_history_step,
    _search_documents_step,
    _search_library_step,
)
from sixsentences_server.chat.tools.steps import _finish_tool_step_live, _start_tool_step_live
from sixsentences_server.chat.turns import _chat_message_payload
from sixsentences_server.core.db import ChatMessageRow


def handle_verify_claim(
    request: TurnRequest, context: TurnContext, state: ToolLoopState, tool_round: ToolRound
) -> RoundOutcome:
    """Check a claim against the evidence, add the works it found; go on with the rounds."""

    claim = str(tool_round.decision.get("claim") or request.question).strip()
    pending_row = _start_tool_step_live(
        request.session,
        request.run,
        tool_round.tool,
        claim,
        tool_round.reason,
        tool_round.round_index + 1,
    )
    step, found = _verify_claim_step(
        request.session,
        request.run,
        request.pool,
        claim,
        tool_round.reason,
        context.works + state.extra_works,
    )
    state.steps.append(step)
    known = {work.id for work in context.works} | {work.id for work in state.extra_works}
    state.extra_works.extend(work for work in found if work.id not in known)
    _finish_tool_step_live(
        request.session,
        pending_row,
        step,
        iteration=tool_round.round_index + 1,
        extra_payload={"kind": "claim_verification"},
    )
    state.tools.pop("verify_claim", None)
    return NEXT_ROUND


def handle_search_in_document(
    request: TurnRequest, context: TurnContext, state: ToolLoopState, tool_round: ToolRound
) -> RoundOutcome:
    """Search the stored documents for a passage; stop the rounds without a query."""

    probe = str(tool_round.decision.get("query", "")).strip()
    if not probe:
        return STOP_ROUNDS
    pending_row = _start_tool_step_live(
        request.session,
        request.run,
        tool_round.tool,
        probe,
        tool_round.reason,
        tool_round.round_index + 1,
    )
    step = _search_documents_step(request.session, request.run, probe, tool_round.reason)
    state.steps.append(step)
    _finish_tool_step_live(request.session, pending_row, step, iteration=tool_round.round_index + 1)
    return NEXT_ROUND  # even zero matches is an answerable, honest finding


def handle_search_library(
    request: TurnRequest, context: TurnContext, state: ToolLoopState, tool_round: ToolRound
) -> RoundOutcome:
    """Search the workspace Library; stop after a pure inventory request, else go on."""

    probe = str(tool_round.decision.get("query", "")).strip() or request.question
    pending_row = _start_tool_step_live(
        request.session,
        request.run,
        tool_round.tool,
        probe,
        tool_round.reason,
        tool_round.round_index + 1,
    )
    step, found = _search_library_step(request.session, request.run, probe, tool_round.reason)
    state.steps.append(step)
    known = {work.id for work in context.works} | {work.id for work in state.extra_works}
    state.extra_works.extend(work for work in found if work.id not in known)
    _finish_tool_step_live(request.session, pending_row, step, iteration=tool_round.round_index + 1)
    state.tools.pop("search_library", None)
    if context.library_inventory_request and context.workspace_action_request is None:
        return STOP_ROUNDS
    return NEXT_ROUND


def handle_recall_history(
    request: TurnRequest, context: TurnContext, state: ToolLoopState, tool_round: ToolRound
) -> RoundOutcome:
    """Recall the user's earlier searches as cards; go on with the rounds."""

    step = _recall_history_step(
        request.session,
        request.run,
        str(tool_round.decision.get("query", "")).strip(),
        tool_round.reason,
        viewer_user_id=request.viewer_user_id,
    )
    state.steps.append(step)
    request.session.add(
        ChatMessageRow(
            org_id=request.run.org_id,
            run_id=request.run.id,
            role="tool",
            content=step.summary,
            payload=_chat_message_payload({**step.model_dump(), "kind": "runs"}),
        )
    )
    request.session.commit()
    state.tools.pop("recall_history", None)  # one recall per turn
    return NEXT_ROUND  # the answer walks through the recalled searches
