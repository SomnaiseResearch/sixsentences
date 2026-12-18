"""Public Writer assistant API, re-exported from the modules that define it.

Code inside this repository imports from the defining modules; this package keeps
the historical import path working for code outside it.
"""

from sixsentences_server.writer.assistant.context import (
    build_context,
    local_writer_project_context_chars,
    writer_selection_prompt,
)
from sixsentences_server.writer.assistant.intents import is_local_writer_edit_request
from sixsentences_server.writer.assistant.limits import MAX_WRITER_EDITS
from sixsentences_server.writer.assistant.protocol import AssistantTurn
from sixsentences_server.writer.assistant.turn import run_assistant_turn

__all__ = [
    "AssistantTurn",
    "build_context",
    "is_local_writer_edit_request",
    "local_writer_project_context_chars",
    "MAX_WRITER_EDITS",
    "run_assistant_turn",
    "writer_selection_prompt",
]
