"""The tool-round handlers of a chat turn, keyed by the tool they run."""

from collections.abc import Callable, Mapping

from sixsentences_server.chat.stages.handlers.edits import (
    handle_edit_pdf_comment,
    handle_edit_table,
)
from sixsentences_server.chat.stages.handlers.interaction import (
    handle_clarify,
    handle_start_search,
    handle_suggest_followups,
    handle_workspace_action,
)
from sixsentences_server.chat.stages.state import (
    RoundOutcome,
    ToolLoopState,
    ToolRound,
    TurnContext,
    TurnRequest,
)

RoundHandler = Callable[[TurnRequest, TurnContext, ToolLoopState, ToolRound], RoundOutcome]

ROUND_HANDLERS: Mapping[str, RoundHandler] = {
    "edit_table": handle_edit_table,
    "edit_pdf_comment": handle_edit_pdf_comment,
    "suggest_followups": handle_suggest_followups,
    "start_search": handle_start_search,
    "workspace_action": handle_workspace_action,
    "clarify": handle_clarify,
}
