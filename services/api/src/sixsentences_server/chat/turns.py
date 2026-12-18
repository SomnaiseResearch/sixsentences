"""Turn identity and cancellation shared by every step of one chat turn."""

from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

from sixsentences_server.llm.base import LLMCancelledError
from sixsentences_server.llm.pool import LLMPool

_CHAT_TURN_ID: ContextVar[str] = ContextVar("sixsentences_chat_turn_id", default="")


@contextmanager
def chat_turn_scope(turn_id: str) -> Any:
    """Attach one durable turn id to every message persisted in this scope."""

    token = _CHAT_TURN_ID.set(turn_id.strip())
    try:
        yield
    finally:
        _CHAT_TURN_ID.reset(token)


def _chat_message_payload(
    payload: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Add the active turn identity without disturbing legacy unscoped calls."""

    resolved = dict(payload or {})
    turn_id = _CHAT_TURN_ID.get()
    if turn_id:
        resolved["turn_id"] = turn_id
    return resolved or None


def _raise_if_chat_cancelled(pool: LLMPool) -> None:
    if pool.cancel_check is not None and pool.cancel_check():
        raise LLMCancelledError("chat turn cancelled")
