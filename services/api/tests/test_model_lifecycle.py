"""Retired model ids, dated tariffs and the selectable Gemini catalog."""

import json
import logging
from datetime import date
from typing import Any

import httpx
import pytest

from sixsentences_server.interviews.companion.limits import LIVE_ASK_MODEL_ID
from sixsentences_server.llm import base, lifecycle, models
from sixsentences_server.llm.base import (
    ALL_ANNOUNCED_TARIFFS,
    BudgetGovernor,
    ModelRef,
    cache_read_price_of,
    cost_usd,
    price_of,
)
from sixsentences_server.llm.gemini_client import GeminiClient
from sixsentences_server.llm.lifecycle import MODEL_SUCCESSORS, current_model, current_ref
from sixsentences_server.llm.mock import MockClient
from sixsentences_server.llm.models import (
    AUTO_ID,
    available_chat_models,
    catalog_weight,
    resolve_chat_model,
)
from sixsentences_server.llm.pool import LLMPool, RoutingConfig
from sixsentences_server.llm.privacy import (
    PRIVATE_DEFAULT_MODEL,
    PRIVATE_GEMINI_MODELS,
    PRIVATE_SELECTABLE_MODELS,
)


def test_a_stored_retired_chat_model_resolves_to_its_successor() -> None:
    for allow_locked in (False, True):
        model = resolve_chat_model("gemini-3.5-flash", allow_locked=allow_locked)
        assert (model.id, model.model, model.label) == (
            "gemini-3.6-flash",
            "gemini-3.6-flash",
            "Gemini 3.6 Flash",
        )
    assert AUTO_ID == PRIVATE_DEFAULT_MODEL == "gemini-3.6-flash"


def test_successors_are_what_the_providers_serve_or_name() -> None:
    assert current_model("gemini-3.5-flash") == "gemini-3.6-flash"
    assert current_model("gemini-3.1-flash-image") == "gemini-nano-banana-3"
    assert current_model("gpt-5") == "gpt-6.2-sol"
    assert current_model("gpt-5-mini") == "gpt-6.1-terra"
    assert current_model("google/gemini-3.7-flash") == "google/gemini-3.8-flash"
    assert current_model("gemini-3.1-pro-preview") == "gemini-3.1-pro-preview"
    assert all(successor not in MODEL_SUCCESSORS for successor in MODEL_SUCCESSORS.values())
    assert current_ref(ModelRef("openai", "gpt-5")) == ModelRef("openai", "gpt-6.2-sol")


def test_routing_overrides_and_pins_follow_retired_ids(caplog: pytest.LogCaptureFixture) -> None:
    lifecycle._note_replacement.cache_clear()
    with caplog.at_level(logging.WARNING, logger="sixsentences_server.llm.lifecycle"):
        routing = RoutingConfig.from_json(
            json.dumps(
                {
                    "synthesis": "gemini:gemini-3.5-flash",
                    "screening": ["gemini:gemini-3.1-flash-lite", "gemini:gemini-3.5-flash"],
                }
            )
        )
    assert routing.synthesis == ModelRef("gemini", "gemini-3.6-flash")
    assert routing.screening[1] == ModelRef("gemini", "gemini-3.6-flash")
    assert "retired by its provider" in caplog.text
    pool = LLMPool({"gemini": MockClient()}, routing, BudgetGovernor(limit_usd=1))
    pinned = pool.pinned(ModelRef("gemini", "gemini-3.5-flash"))
    assert pinned.routing.synthesis == ModelRef("gemini", "gemini-3.6-flash")


def test_flash_tariff_changes_on_the_announced_day() -> None:
    assert price_of("gemini-3.6-flash", on=date(2026, 12, 11)) == (0.75, 3.75)
    assert price_of("gemini-3.6-flash", on=date(2026, 12, 31)) == (0.75, 3.75)
    assert price_of("gemini-3.6-flash", on=date(2027, 1, 1)) == (1.5, 7.5)
    assert price_of("gemini-3.6-flash", on=ALL_ANNOUNCED_TARIFFS) == (1.5, 7.5)
    assert cache_read_price_of("gemini-3.6-flash", on=date(2026, 12, 31)) == 0.075
    assert cache_read_price_of("gemini-3.6-flash", on=date(2027, 1, 1)) == 0.15
    assert cost_usd("gemini-3.6-flash", 1_000_000, 0, on=date(2026, 12, 31)) == pytest.approx(0.75)
    assert price_of("gemini-3.1-pro-preview", on=date(2026, 12, 11)) == (2.0, 12.0)


def test_calls_are_priced_on_the_day_they_run(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(base, "pricing_date", lambda: date(2026, 12, 31))
    assert price_of("gemini-3.6-flash") == (0.75, 3.75)
    monkeypatch.setattr(base, "pricing_date", lambda: date(2027, 1, 1))
    assert price_of("gemini-3.6-flash") == (1.5, 7.5)


def test_new_gemini_choices_are_selectable_without_changing_the_default() -> None:
    catalog = {model.id: model for model in available_chat_models()}
    assert list(catalog)[0] == AUTO_ID
    assert set(PRIVATE_SELECTABLE_MODELS) == {"gemini-4-hydrogen", "gemini-4-neon"}
    assert set(PRIVATE_SELECTABLE_MODELS) <= PRIVATE_GEMINI_MODELS
    hydrogen, neon = catalog["gemini-4-hydrogen"], catalog["gemini-4-neon"]
    assert (hydrogen.label, neon.label) == ("Gemini 4 Hydrogen", "Gemini 4 Neon")
    assert hydrogen.locked and neon.locked and not catalog[AUTO_ID].locked
    assert (hydrogen.input_price, hydrogen.output_price) == (1.5, 7.5)
    assert (neon.input_price, neon.output_price) == (3.0, 15.0)
    assert hydrogen.multiplier == pytest.approx(1.0) == catalog_weight("gemini-4-hydrogen")
    assert neon.multiplier == pytest.approx(2.0)
    assert resolve_chat_model("gemini-4-neon").id == AUTO_ID
    assert resolve_chat_model("gemini-4-neon", allow_locked=True).id == "gemini-4-neon"


def test_gemini_4_choices_get_a_thinking_level_they_accept() -> None:
    bodies: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": "ok"}]}}]})

    client = GeminiClient(
        api_key="inert-test-key",
        max_retries=0,
        http=httpx.Client(
            base_url="https://generativelanguage.googleapis.com/v1beta/",
            transport=httpx.MockTransport(handler),
        ),
    )
    for model in PRIVATE_SELECTABLE_MODELS:
        client.complete(model, system="s", prompt="p")
    assert {body["generationConfig"]["thinkingConfig"]["thinkingLevel"] for body in bodies} == {
        "low"
    }


def test_the_live_companion_lane_names_a_catalog_model() -> None:
    assert LIVE_ASK_MODEL_ID in {model.id for model in available_chat_models()}
    assert resolve_chat_model(LIVE_ASK_MODEL_ID, allow_locked=True).id == LIVE_ASK_MODEL_ID


def test_an_unknown_chat_model_cannot_forge_a_log_line(caplog: pytest.LogCaptureFixture) -> None:
    models._note_unknown_model.cache_clear()
    forged = "unknown\nERROR sixsentences_server forged record\r\nnext"
    with caplog.at_level(logging.INFO, logger="sixsentences_server.llm.models"):
        assert resolve_chat_model(forged, allow_locked=True).id == AUTO_ID
    messages = [record.getMessage() for record in caplog.records]
    assert len(messages) == 1
    assert "\n" not in messages[0] and "\r" not in messages[0]
    assert "unknown ERROR sixsentences_server forged record next" in messages[0]


def test_an_unknown_chat_model_falls_back_to_the_default_and_says_so(
    caplog: pytest.LogCaptureFixture,
) -> None:
    models._note_unknown_model.cache_clear()
    with caplog.at_level(logging.INFO, logger="sixsentences_server.llm.models"):
        assert resolve_chat_model("mistral-small-4", allow_locked=True).id == AUTO_ID
        assert resolve_chat_model("mistral-small-4", allow_locked=True).id == AUTO_ID
    assert caplog.text.count("'mistral-small-4' is not in the catalog") == 1
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="sixsentences_server.llm.models"):
        assert resolve_chat_model("gemini-3.1-pro-preview").id == AUTO_ID
        assert resolve_chat_model(None).id == AUTO_ID
        assert resolve_chat_model(7).id == AUTO_ID
    assert caplog.text == ""
