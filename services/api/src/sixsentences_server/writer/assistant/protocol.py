"""Reply contract of the Writer agent: the turn result, its JSON payload, the legacy adapter."""

import json
from dataclasses import dataclass, field
from typing import Any

from sixsentences_server.core.structured_output import (
    extract_structured_object,
    request_structured_completion,
)

_WRITER_RESPONSE_KEYS = frozenset({"reply", "edits", "visual_request", "workspace_actions"})


@dataclass(frozen=True)
class _WriterAgentResponse:
    """Minimal completion returned after adapting a legacy Writer payload."""

    text: str


class _WriterAgentProtocolFallback(RuntimeError):
    """Signal that an unstructured response should use the existing safe recovery."""

    def __init__(self, raw_response: str) -> None:
        super().__init__("writer response did not match the agent decision contract")
        self.raw_response = raw_response


def _writer_json_object(value: str) -> dict[str, Any] | None:
    """Extract one schema-shaped JSON object from a provider response.

    Some reasoning models wrap otherwise valid JSON in prose or a fenced
    block. ``json.loads`` rejects that entire answer. ``raw_decode`` lets us
    recover only a complete object and still rejects truncated or arbitrary
    text. Requiring a Writer schema key avoids accepting an unrelated object
    from model commentary.
    """

    candidate = extract_structured_object(value, required_keys={"reply"})
    if candidate is None or not isinstance(candidate.get("reply"), str):
        return None
    normalized = dict(candidate)
    # Preserve explicitly malformed action fields so deterministic validation
    # can reject them. Coercing them to empty values here would make a partial
    # or missing outcome indistinguishable from an intentional answer-only turn.
    normalized.setdefault("edits", [])
    normalized.setdefault("visual_request", None)
    normalized.setdefault("workspace_actions", [])
    return normalized


class _WriterAgentPool:
    """Adapt the previous direct Writer JSON contract to the iterative loop.

    Existing configured models may need a deployment cycle before they follow
    the Decide -> Act -> Observe envelope consistently. A complete legacy
    Writer payload is therefore treated as an immediate finish decision. New
    models retain the native tool/finish decision unchanged.
    """

    def __init__(
        self,
        pool: Any,
        *,
        legacy_system: str,
        legacy_prompt: str,
        legacy_max_tokens: int,
    ) -> None:
        self._pool = pool
        self._legacy_system = legacy_system
        self._legacy_prompt = legacy_prompt
        self._legacy_max_tokens = legacy_max_tokens
        self._provider_structured_output = callable(getattr(pool, "complete_json", None))
        self.last_text = ""
        self.last_was_legacy = False

    @property
    def cancel_check(self) -> Any:
        """Expose the configured request cancellation callback to AgentRunner."""

        return getattr(self._pool, "cancel_check", None)

    def complete(
        self,
        _task: Any,
        *,
        system: str,
        prompt: str,
        max_tokens: int,
    ) -> Any:
        """Complete one loop decision through the wrapped provider route."""

        return self._complete(system=system, prompt=prompt, max_tokens=max_tokens)

    def complete_json(
        self,
        _task: Any,
        *,
        system: str,
        prompt: str,
        max_tokens: int,
    ) -> Any:
        """Prefer the wrapped pool's provider-enforced structured response."""

        return self._complete(system=system, prompt=prompt, max_tokens=max_tokens)

    def _complete(self, *, system: str, prompt: str, max_tokens: int) -> Any:
        response = request_structured_completion(
            self._pool,
            system=system,
            prompt=prompt,
            max_tokens=max_tokens,
        )
        raw = str(getattr(response, "text", "")).strip()
        self.last_text = raw
        self.last_was_legacy = False
        decision = extract_structured_object(raw, required_keys={"action"})
        action = str((decision or {}).get("action") or "").strip().casefold()
        if action in {"tool", "finish"}:
            return response
        legacy = _writer_json_object(raw)
        if legacy is None:
            raise _WriterAgentProtocolFallback(raw)
        if self._provider_structured_output and "OBSERVATIONS FROM COMPLETED STEPS:\n[]" in prompt:
            grounded_response = request_structured_completion(
                self._pool,
                system=self._legacy_system,
                prompt=self._legacy_prompt,
                max_tokens=self._legacy_max_tokens,
            )
            grounded_raw = str(getattr(grounded_response, "text", "")).strip()
            grounded_legacy = _writer_json_object(grounded_raw)
            if grounded_legacy is None:
                raise _WriterAgentProtocolFallback(grounded_raw)
            raw = grounded_raw
            legacy = grounded_legacy
            self.last_text = raw
        self.last_was_legacy = True
        wrapped = {
            "action": "finish",
            "update": "Prepared the manuscript result for validation.",
            "final": legacy,
        }
        return _WriterAgentResponse(text=json.dumps(wrapped, ensure_ascii=False))


@dataclass
class AssistantTurn:
    reply: str
    edits: list[dict[str, Any]] = field(default_factory=list)
    visual_request: dict[str, Any] | None = None
    workspace_actions: list[dict[str, Any]] = field(default_factory=list)
    verification: dict[str, Any] | None = None
    tools_used: tuple[str, ...] = field(default_factory=tuple)
