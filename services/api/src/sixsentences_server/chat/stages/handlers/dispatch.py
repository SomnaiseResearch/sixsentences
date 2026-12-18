"""The tool-round handlers of a chat turn, keyed by the tool they run."""

from collections.abc import Callable, Mapping

from sixsentences_server.chat.stages.handlers.edits import (
    handle_edit_pdf_comment,
    handle_edit_table,
)
from sixsentences_server.chat.stages.handlers.evidence import (
    handle_recall_history,
    handle_search_in_document,
    handle_search_library,
    handle_verify_claim,
)
from sixsentences_server.chat.stages.handlers.interaction import (
    handle_clarify,
    handle_start_search,
    handle_suggest_followups,
    handle_workspace_action,
)
from sixsentences_server.chat.stages.handlers.outputs import (
    handle_export_works,
    handle_extract_data,
    handle_show_chart,
    handle_translate_passage,
)
from sixsentences_server.chat.stages.handlers.papers import (
    handle_cite,
    handle_compare_papers,
    handle_read_paper,
    handle_save_paper,
    handle_show_paper,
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
    "verify_claim": handle_verify_claim,
    "read_paper": handle_read_paper,
    "cite": handle_cite,
    "show_paper": handle_show_paper,
    "save_paper": handle_save_paper,
    "search_in_document": handle_search_in_document,
    "search_library": handle_search_library,
    "recall_history": handle_recall_history,
    "export_works": handle_export_works,
    "compare_papers": handle_compare_papers,
    "extract_data": handle_extract_data,
    "translate_passage": handle_translate_passage,
    "show_chart": handle_show_chart,
}
