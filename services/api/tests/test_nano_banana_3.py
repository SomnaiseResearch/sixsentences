"""Nano Banana 3 figure renders: request differences, fast mode and cost accounting."""

import base64
from collections.abc import Iterator
from io import BytesIO
from typing import Any

import httpx
import pytest
from PIL import Image

from sixsentences_server.config import get_settings
from sixsentences_server.figures.service import (
    FIGURE_MODELS,
    IMAGE_MODEL_PROFILES,
    FigureGenerationError,
    _post_google,
    figure_model_entry,
    figure_model_ids,
    figure_stall_minutes,
    render_figure,
    resolve_figure_model,
)
from sixsentences_server.llm.base import cost_usd
from sixsentences_server.llm.gemini_pricing import (
    GEMINI_IMAGE_TOKENS_BY_SIZE,
    gemini_projected_cost_usd,
    gemini_usage_cost_usd,
)
from sixsentences_server.llm.lifecycle import current_model

NB3 = "gemini-nano-banana-3"


@pytest.fixture()
def confirmed_direct_gemini(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("SIX_GEMINI_API_KEY", "key")
    monkeypatch.setenv("SIX_GEMINI_DATA_PROCESSING_CONFIRMED", "1")
    get_settings.cache_clear()
    try:
        yield
    finally:
        get_settings.cache_clear()


def _png_payload(image_tokens: int = 1_120) -> dict[str, Any]:
    buffer = BytesIO()
    Image.new("RGB", (8, 8), color="white").save(buffer, format="PNG")
    encoded = base64.b64encode(buffer.getvalue()).decode("ascii")
    inline = {"inlineData": {"mimeType": "image/png", "data": encoded}}
    return {
        "usageMetadata": {
            "serviceTier": "standard",
            "promptTokenCount": 400,
            "candidatesTokenCount": image_tokens + 20,
            "thoughtsTokenCount": 30,
            "candidatesTokensDetails": [
                {"modality": "IMAGE", "tokenCount": image_tokens},
                {"modality": "TEXT", "tokenCount": 20},
            ],
        },
        "candidates": [{"content": {"parts": [{"text": "done"}, inline]}}],
    }


def _capture(monkeypatch: pytest.MonkeyPatch, payload: dict[str, Any]) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    def fake_post(*args: Any, **kwargs: Any) -> httpx.Response:
        calls.append({"url": args[0] if args else kwargs.get("url"), **kwargs})
        return httpx.Response(200, json=payload)

    monkeypatch.setattr(httpx, "post", fake_post)
    return calls


def test_the_picker_offers_nano_banana_3_and_keeps_pro_as_the_default() -> None:
    assert FIGURE_MODELS[0]["id"] == "auto"
    assert resolve_figure_model("auto", "google", "unused") == "gemini-3-pro-image"
    assert resolve_figure_model("nano-banana-pro", "google", "unused") == "gemini-3-pro-image"
    assert resolve_figure_model("nano-banana-3", "google", "unused") == NB3
    assert resolve_figure_model("nano-banana-3-fast", "google", "unused") == NB3
    assert figure_model_entry("nano-banana-3")["thinking"] == "high"
    fast = figure_model_entry("nano-banana-3-fast")
    assert (fast["resolution"], fast["thinking"]) == ("1k", "minimal")
    assert "gemini-3.1-flash-image" not in {entry["google"] for entry in FIGURE_MODELS}


def test_the_retired_nano_banana_2_choice_resolves_to_the_fast_mode() -> None:
    assert "nano-banana-2" in figure_model_ids()
    assert figure_model_entry("nano-banana-2")["id"] == "nano-banana-3-fast"
    assert resolve_figure_model("nano-banana-2", "google", "unused") == NB3
    assert current_model("gemini-3.1-flash-image") == NB3


def test_nano_banana_3_requests_png_with_a_thinking_level_and_no_output_cap(
    monkeypatch: pytest.MonkeyPatch,
    confirmed_direct_gemini: None,
) -> None:
    calls = _capture(monkeypatch, _png_payload(3_780))
    projected: list[float] = []
    recorded: list[tuple[str, str, float, str]] = []

    image = _post_google(
        "draw the method",
        api_key="key",
        model=NB3,
        timeout=420.0,
        resolution="4k",
        aspect_ratio="16:9",
        thinking_level="high",
        before_request=projected.append,
        on_cost=lambda *args: recorded.append(args),
    )

    assert image.startswith(b"\x89PNG")
    generation = calls[0]["json"]["generationConfig"]
    assert "maxOutputTokens" not in generation
    assert generation["responseFormat"] == {"image": {"mimeType": "IMAGE_PNG"}}
    assert generation["thinkingConfig"] == {"thinkingLevel": "high"}
    assert generation["imageConfig"] == {"imageSize": "4K", "aspectRatio": "16:9"}
    assert calls[0]["json"]["serviceTier"] == "standard"
    assert calls[0]["timeout"] == 420.0
    assert calls[0]["url"].endswith(f"/models/{NB3}:generateContent")
    expected = gemini_usage_cost_usd(
        NB3, _png_payload(3_780)["usageMetadata"], output_image_count=1, image_size="4K"
    )
    assert expected is not None
    assert recorded == [("figure_render", NB3, expected[0], "gemini_usage")]
    assert expected[0] == pytest.approx(cost_usd(NB3, 400, 50) + 3_780 * 30 / 1e6)
    prompt_tokens = len(b"draw the method") + 512
    assert projected == [
        pytest.approx(
            gemini_projected_cost_usd(
                NB3, prompt_tokens, 16_384, output_image_count=1, image_size="4K"
            )
        )
    ]


def test_nano_banana_3_thinks_minimally_unless_a_mode_names_a_level(
    monkeypatch: pytest.MonkeyPatch,
    confirmed_direct_gemini: None,
) -> None:
    calls = _capture(monkeypatch, _png_payload())
    _post_google("draw", api_key="key", model=NB3, timeout=30.0, resolution="1k")
    assert calls[0]["json"]["generationConfig"]["thinkingConfig"] == {"thinkingLevel": "minimal"}
    with pytest.raises(FigureGenerationError, match="available private visual model"):
        _post_google("draw", api_key="key", model=NB3, timeout=30.0, thinking_level="low")


def test_nano_banana_pro_requests_stay_unchanged(
    monkeypatch: pytest.MonkeyPatch,
    confirmed_direct_gemini: None,
) -> None:
    calls = _capture(monkeypatch, _png_payload())
    _post_google("draw", api_key="key", model="gemini-3-pro-image", timeout=30.0)
    generation = calls[0]["json"]["generationConfig"]
    assert generation["maxOutputTokens"] == 8192
    assert "responseFormat" not in generation
    assert "thinkingConfig" not in generation


def test_nano_banana_3_reserve_covers_its_output_limit_as_thinking_or_four_4k_images() -> None:
    assert GEMINI_IMAGE_TOKENS_BY_SIZE[NB3] == {"1K": 1_120, "2K": 1_680, "4K": 3_780}
    assert IMAGE_MODEL_PROFILES[NB3].reserve_output_tokens == 16_384
    reserve = gemini_projected_cost_usd(NB3, 1_000, 16_384, output_image_count=1, image_size="4K")
    assert reserve == pytest.approx(cost_usd(NB3, 1_000, 0) + 16_384 * 30 / 1e6)
    assert reserve >= cost_usd(NB3, 1_000, 65_536)
    assert reserve >= cost_usd(NB3, 1_000, 0) + 4 * 3_780 * 30 / 1e6
    pro = gemini_projected_cost_usd(
        "gemini-3-pro-image", 1_000, 8_192, output_image_count=1, image_size="4K"
    )
    assert reserve < pro


@pytest.mark.parametrize(("size", "price"), [("1K", 0.0336), ("2K", 0.0504), ("4K", 0.1134)])
def test_nano_banana_3_image_estimate_uses_the_published_tokens_per_size(
    size: str, price: float
) -> None:
    billed = gemini_usage_cost_usd(
        NB3,
        {"promptTokenCount": 100, "candidatesTokenCount": 5_000},
        output_image_count=1,
        image_size=size,
    )
    assert billed is not None
    tokens = GEMINI_IMAGE_TOKENS_BY_SIZE[NB3][size]
    assert billed == (pytest.approx(cost_usd(NB3, 100, 5_000 - tokens) + price), "gemini_estimate")


def test_render_waits_long_enough_for_a_4k_nano_banana_3_image(
    monkeypatch: pytest.MonkeyPatch,
    confirmed_direct_gemini: None,
) -> None:
    calls = _capture(monkeypatch, _png_payload())
    render_figure("draw", api_key="key", model=NB3, resolution="4k", review_passes=0)
    assert calls[0]["timeout"] == IMAGE_MODEL_PROFILES[NB3].timeout_seconds >= 300
    calls.clear()
    render_figure("draw", api_key="key", model="gemini-3-pro-image", review_passes=0)
    assert calls[0]["timeout"] == 180.0


def test_slow_models_get_a_longer_stall_window() -> None:
    assert figure_stall_minutes("gemini-3-pro-image", 1) == 9
    assert figure_stall_minutes("", 0) == 5
    assert figure_stall_minutes(NB3, 0) == 9
    assert figure_stall_minutes(NB3, 2) == 25


def test_fast_mode_and_a_queued_retired_model_render_on_nano_banana_3(
    corpus: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    from api_seams import api_attr, patch_api
    from fastapi.testclient import TestClient

    from sixsentences_server.api.app import create_app
    from sixsentences_server.core.db import FigureRow, db_session

    client = TestClient(create_app())
    registered = client.post(
        "/auth/register",
        json={
            "email": "owner@example.org",
            "password": "StrongPass123!",
            "org_name": "Acme",
            "name": "Test",
        },
    )
    client.headers["Authorization"] = f"Bearer {registered.json()['token']}"
    monkeypatch.setenv("SIX_GEMINI_API_KEY", "test-google-key")
    monkeypatch.setenv("SIX_GEMINI_DATA_PROCESSING_CONFIRMED", "1")
    patch_api(monkeypatch, "_build_pool", lambda _settings: None)
    get_settings.cache_clear()
    calls: list[dict[str, Any]] = []

    def fake_render(prompt: str, **kwargs: Any) -> bytes:
        calls.append(kwargs)
        return b"\x89PNG fake image bytes"

    patch_api(monkeypatch, "render_figure", fake_render)
    try:
        created = client.post(
            "/figures",
            json={
                "prompt": "A workflow schematic",
                "model": "nano-banana-3-fast",
                "resolution": "4k",
            },
        )
        assert created.status_code == 202, created.text
        figure = created.json()
        assert figure["config"]["resolution"] == "1k"
        assert "thinking_level" not in figure["config"]
        assert (calls[-1]["model"], calls[-1]["resolution"]) == (NB3, "1k")
        assert calls[-1]["thinking_level"] == "minimal"

        with db_session() as session:
            row = session.get(FigureRow, figure["id"])
            assert row is not None
            config = dict(row.config or {})
            config.pop("thinking_level")
            row.config = config
            row.status = "pending"
            row.model = "gemini-3.1-flash-image"
        api_attr("_execute_figure")(figure["id"])
        assert calls[-1]["model"] == NB3
        assert calls[-1]["thinking_level"] is None
        with db_session() as session:
            row = session.get(FigureRow, figure["id"])
            assert row is not None and row.model == NB3 and row.status == "ok"
    finally:
        get_settings.cache_clear()
