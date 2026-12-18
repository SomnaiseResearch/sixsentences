"""Round handlers that change saved results: table edits and PDF comments."""

from sixsentences_server.chat.editing.resources import (
    _apply_pdf_comment_mutation,
    _apply_table_mutation,
)
from sixsentences_server.chat.intents import _DELETE_VERB
from sixsentences_server.chat.stages.state import (
    NEXT_ROUND,
    RoundOutcome,
    ToolLoopState,
    ToolRound,
    TurnContext,
    TurnRequest,
)
from sixsentences_server.chat.tools.steps import _finish_tool_step_live, _start_tool_step_live
from sixsentences_server.chat.types import ToolStep


def handle_edit_table(
    request: TurnRequest, context: TurnContext, state: ToolLoopState, tool_round: ToolRound
) -> RoundOutcome:
    """Apply the requested edit to a saved table and record the step; go on with the rounds."""

    raw_message_id = tool_round.decision.get("message_id")
    raw_revision = tool_round.decision.get("expected_revision")
    try:
        message_id = int(raw_message_id) if raw_message_id not in (None, "") else None
        expected_revision = int(raw_revision) if raw_revision not in (None, "") else None
    except (TypeError, ValueError):
        message_id = None
        expected_revision = None
    operations = [
        dict(operation)
        for operation in (tool_round.decision.get("operations") or [])
        if isinstance(operation, dict)
    ]
    pending_row = _start_tool_step_live(
        request.session,
        request.run,
        tool_round.tool,
        str(raw_message_id or "latest table"),
        tool_round.reason,
        tool_round.round_index + 1,
    )
    try:
        result = _apply_table_mutation(
            request.session,
            request.run,
            message_id=message_id,
            expected_revision=expected_revision,
            operations=operations,
            allow_delete=bool(_DELETE_VERB.search(request.question)),
        )
        step = ToolStep(
            tool=tool_round.tool,
            query=str(raw_message_id or "latest table"),
            reason=tool_round.reason,
            results=[result],
        )
    except (TypeError, ValueError) as exc:
        step = ToolStep(
            tool=tool_round.tool,
            query=str(raw_message_id or "latest table"),
            reason=tool_round.reason,
            results=[{"error": str(exc)}],
            status="failed",
        )
    state.steps.append(step)
    _finish_tool_step_live(
        request.session,
        pending_row,
        step,
        iteration=tool_round.round_index + 1,
        extra_payload={"kind": "table_mutation"},
    )
    state.tools.pop("edit_table", None)
    return NEXT_ROUND


def handle_edit_pdf_comment(
    request: TurnRequest, context: TurnContext, state: ToolLoopState, tool_round: ToolRound
) -> RoundOutcome:
    """Add, change or remove a PDF comment and record the step; go on with the rounds."""

    document_candidates = context.editable_resources.get("documents") or []
    raw_document_id = tool_round.decision.get("document_id")
    raw_annotation_id = tool_round.decision.get("annotation_id")
    try:
        document_id = int(
            raw_document_id
            if raw_document_id not in (None, "")
            else document_candidates[0]["document_id"]
        )
        annotation_id = int(raw_annotation_id) if raw_annotation_id not in (None, "") else None
    except (IndexError, KeyError, TypeError, ValueError):
        document_id = 0
        annotation_id = None
    operation = str(tool_round.decision.get("operation") or "").strip().lower()
    pending_row = _start_tool_step_live(
        request.session,
        request.run,
        tool_round.tool,
        operation or "PDF comment",
        tool_round.reason,
        tool_round.round_index + 1,
    )
    try:
        result = _apply_pdf_comment_mutation(
            request.session,
            request.run,
            operation=operation,
            document_id=document_id,
            annotation_id=annotation_id,
            expected_state=str(tool_round.decision.get("expected_state") or ""),
            page=tool_round.decision.get("page"),
            quote=str(tool_round.decision.get("quote") or ""),
            note=(
                str(tool_round.decision.get("note"))
                if tool_round.decision.get("note") is not None
                else None
            ),
            color=str(tool_round.decision.get("color") or "").strip().lower(),
            allow_delete=bool(_DELETE_VERB.search(request.question)),
        )
        step = ToolStep(
            tool=tool_round.tool,
            query=operation,
            reason=tool_round.reason,
            results=[result],
        )
    except (TypeError, ValueError) as exc:
        step = ToolStep(
            tool=tool_round.tool,
            query=operation or "PDF comment",
            reason=tool_round.reason,
            results=[{"error": str(exc)}],
            status="failed",
        )
    state.steps.append(step)
    _finish_tool_step_live(
        request.session,
        pending_row,
        step,
        iteration=tool_round.round_index + 1,
        extra_payload={"kind": "annotation_mutation"},
    )
    state.tools.pop("edit_pdf_comment", None)
    return NEXT_ROUND
