"""The tool rounds of a chat turn: decide, dispatch to a handler or retrieve, repeat."""

from sixsentences_server.chat.stages.decision import decide_round
from sixsentences_server.chat.stages.handlers.dispatch import ROUND_HANDLERS
from sixsentences_server.chat.stages.retrieval import run_retrieval
from sixsentences_server.chat.stages.state import (
    RoundOutcome,
    ToolLoopState,
    ToolPlan,
    TurnContext,
    TurnRequest,
)
from sixsentences_server.chat.types import ChatAnswer


def run_tool_rounds(
    request: TurnRequest,
    context: TurnContext,
    history: str,
    state: ToolLoopState,
    plan: ToolPlan,
    direct_urls: list[str],
    tool_rounds: int,
) -> ChatAnswer | None:
    """Run the tool rounds: decide each one, then run its handler or the shared retrieval.

    Returns the answer a handler ended the turn with, or None when the rounds are over.
    """

    for round_index in range(len(state.steps), tool_rounds):
        decided = decide_round(request, context, history, state, plan, round_index)
        if isinstance(decided, RoundOutcome):
            if decided.next == "break":
                break
            continue
        tool_round = decided
        handler = ROUND_HANDLERS.get(tool_round.tool)
        if handler is not None:
            outcome = handler(request, context, state, tool_round)
            if outcome.answer is not None:
                return outcome.answer
            if outcome.next == "break":
                break
            continue
        outcome = run_retrieval(request, context, state, tool_round, direct_urls)
        if outcome.next == "break":
            break
    return None
