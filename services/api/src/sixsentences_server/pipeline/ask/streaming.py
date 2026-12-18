"""The answer's live stream on the run timeline: attempts, text and reasoning deltas."""

from uuid import uuid4

from sixsentences_server.core.answer_output import complete_public_answer
from sixsentences_server.core.models import StageName
from sixsentences_server.llm.base import LLMResponse
from sixsentences_server.llm.pool import LLMPool
from sixsentences_server.pipeline.run import RunRecorder


def _stream_ask_completion(
    pool: LLMPool,
    recorder: RunRecorder,
    *,
    system: str,
    prompt: str,
    max_tokens: int,
    sources: int,
    reasoning: bool = False,
) -> LLMResponse:
    """Publish an answer only after whole-output validation and bounded repair."""
    pending = ""
    pending_reasoning = ""
    attempt_id = uuid4().hex

    def started_payload() -> dict[str, object]:
        return {
            "attempt_id": attempt_id,
            "sources": sources,
            "label": (
                "Writing the answer from the retrieved papers and pages"
                if sources
                else "Writing a direct answer to your question"
            ),
        }

    def flush() -> None:
        nonlocal pending
        if not pending:
            return
        recorder.emit(
            StageName.REPORT,
            "ask_answer_delta",
            {"attempt_id": attempt_id, "delta": pending},
        )
        pending = ""

    def on_delta(delta: str) -> None:
        nonlocal pending
        pending += delta
        if len(pending) >= 72 or "\n" in pending:
            flush()

    def flush_reasoning() -> None:
        nonlocal pending_reasoning
        if not pending_reasoning:
            return
        recorder.emit(
            StageName.REPORT,
            "ask_reasoning_delta",
            {"attempt_id": attempt_id, "reasoning": pending_reasoning},
        )
        pending_reasoning = ""

    def on_reasoning(delta: str) -> None:
        nonlocal pending_reasoning
        pending_reasoning += delta
        if len(pending_reasoning) >= 72 or "\n" in pending_reasoning:
            flush_reasoning()

    def on_stream_reset() -> None:
        """Discard one interrupted draft before the routed fallback starts.

        OpenRouter-compatible streams can fail after a few visible tokens. The
        pool may then continue with its independently routed fallback, but the
        UI must never concatenate both models. Attempt ids make the handoff
        explicit: the old draft is aborted and a fresh visible attempt starts.
        """

        nonlocal attempt_id, pending, pending_reasoning
        recorder.emit(
            StageName.REPORT,
            "ask_answer_aborted",
            {"attempt_id": attempt_id},
        )
        pending = ""
        pending_reasoning = ""
        attempt_id = uuid4().hex
        recorder.emit(StageName.REPORT, "ask_answer_started", started_payload())

    recorder.emit(
        StageName.REPORT,
        "ask_answer_started",
        started_payload(),
    )
    try:
        response = complete_public_answer(
            pool,
            system=system,
            prompt=prompt,
            max_tokens=max_tokens,
            on_reasoning=on_reasoning if reasoning else None,
            on_stream_reset=on_stream_reset,
        )
    except Exception:
        recorder.emit(
            StageName.REPORT,
            "ask_answer_aborted",
            {"attempt_id": attempt_id},
        )
        raise
    on_delta(response.text)
    flush()
    flush_reasoning()
    recorder.emit(
        StageName.REPORT,
        "ask_answer_finalizing",
        {
            "attempt_id": attempt_id,
            "label": (
                "Verifying cited claims against the retrieved sources"
                if sources
                else "Finalizing the answer"
            ),
        },
    )
    return response
