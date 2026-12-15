"""Retired provider model ids and the models that replace them.

Stored choices keep naming a model after its provider retires it: chat model
selections, queued figures and recordings, ``SIX_FIGURE_MODEL`` and
``SIX_LLM_ROUTING``. Resolving them here keeps those choices working on the
model the provider names as the replacement, instead of failing at the provider
or silently falling back to a default.
"""

import logging
from functools import lru_cache
from types import MappingProxyType

from sixsentences_server.llm.base import ModelRef

_LOG = logging.getLogger(__name__)

MODEL_SUCCESSORS = MappingProxyType(
    {
        "gemini-3.5-flash": "gemini-3.6-flash",
        "gemini-3.1-flash-image": "gemini-nano-banana-3",
        "google/gemini-3.5-flash": "google/gemini-3.6-flash",
        "google/gemini-3.7-flash": "google/gemini-3.8-flash",
        "gpt-5": "gpt-6.2-sol",
        "gpt-5-mini": "gpt-6.1-terra",
        "gpt-5-nano": "gpt-6-luna",
    }
)


def current_model(model: str) -> str:
    """Return the model that serves a possibly retired model id today.

    Google routes the retired Gemini ids to these successors itself and OpenAI
    names them as replacements, so the successor is what the provider runs or
    recommends; the mapping never changes a model that is still served.
    """
    seen = {model}
    while (successor := MODEL_SUCCESSORS.get(model)) is not None and successor not in seen:
        seen.add(successor)
        model = successor
    return model


def current_ref(ref: ModelRef) -> ModelRef:
    """Return the route of a configured model with a retired id replaced."""
    model = current_model(ref.model)
    if model == ref.model:
        return ref
    _note_replacement(ref, model)
    return ModelRef(ref.provider, model)


@lru_cache(maxsize=64)
def _note_replacement(ref: ModelRef, model: str) -> None:
    _LOG.warning(
        "configured model %s is retired by its provider; using its successor %s:%s",
        ref,
        ref.provider,
        model,
    )
