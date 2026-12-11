"""Gemini Transcribe 1 as an interview transcription option."""

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from sixsentences_server.config import get_settings
from sixsentences_server.interviews.service import (
    TRANSCRIBE_MODELS,
    TranscriptionError,
    _projected_transcription_cost,
    resolve_transcribe_model,
    separate_chunk_speakers,
    transcribe_chunk,
    transcribe_model_ids,
)
from sixsentences_server.llm.base import cost_usd
from sixsentences_server.llm.lifecycle import current_model

MODEL = "gemini-transcribe-1"


@pytest.fixture()
def confirmed_direct_gemini(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("SIX_GEMINI_API_KEY", "key")
    monkeypatch.setenv("SIX_GEMINI_DATA_PROCESSING_CONFIRMED", "1")
    get_settings.cache_clear()
    try:
        yield
    finally:
        get_settings.cache_clear()


def _turn(speaker: str, text: str, start: str, end: str) -> dict[str, Any]:
    return {
        "text": text,
        "audioTranscription": {
            "text": text,
            "speakerLabel": speaker,
            "languageCode": "de",
            "words": [
                {"word": text.split()[0], "startOffset": start, "endOffset": start},
                {"word": text.split()[-1], "startOffset": end, "endOffset": end},
            ],
        },
    }


def _transcribe(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    payload: dict[str, Any],
    **kwargs: Any,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    calls: list[dict[str, Any]] = []

    def fake_post(*args: Any, **post_kwargs: Any) -> httpx.Response:
        calls.append({"url": args[0], **post_kwargs})
        return httpx.Response(200, json=payload)

    monkeypatch.setattr(httpx, "post", fake_post)
    chunk = tmp_path / "chunk.mp3"
    chunk.write_bytes(b"ID3 synthetic audio")
    segments = transcribe_chunk(
        chunk,
        api_key="key",
        model=MODEL,
        provider="google",
        language=kwargs.pop("language", "de"),
        offset_ms=kwargs.pop("offset_ms", 600_000),
        context_tail="S1: Earlier turn",
        **kwargs,
    )
    return segments, calls


def test_the_transcription_option_is_offered_without_changing_the_default() -> None:
    assert "gemini-transcribe" in transcribe_model_ids()
    assert resolve_transcribe_model("gemini-transcribe", "google") == MODEL
    assert resolve_transcribe_model("auto", "google") == "gemini-3.6-flash"
    assert TRANSCRIBE_MODELS[0]["id"] == "auto"
    assert current_model("gemini-3.5-flash") == "gemini-3.6-flash"


def test_a_transcription_model_gets_audio_and_a_transcription_config_only(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, confirmed_direct_gemini: None
) -> None:
    payload = {
        "candidates": [{"content": {"parts": [_turn("spk:0", "Guten Tag", "0.1s", "0.9s")]}}]
    }
    _, calls = _transcribe(monkeypatch, tmp_path, payload)
    body = calls[0]["json"]
    assert calls[0]["url"].endswith(f"/models/{MODEL}:generateContent")
    assert [list(part) for part in body["contents"][0]["parts"]] == [["inline_data"]]
    config = body["generationConfig"]
    assert config["audioTranscriptionConfig"] == {
        "diarization": True,
        "wordTimestamp": True,
        "languageCodes": ["de-DE"],
    }
    assert config["maxOutputTokens"] == 16_000
    assert "thinkingConfig" not in config and "responseMimeType" not in config
    assert body["serviceTier"] == "standard"


def test_detected_languages_send_no_language_code(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, confirmed_direct_gemini: None
) -> None:
    payload = {"candidates": [{"content": {"parts": [_turn("spk:0", "Hello there", "0s", "1s")]}}]}
    _, calls = _transcribe(monkeypatch, tmp_path, payload, language="auto")
    assert "languageCodes" not in calls[0]["json"]["generationConfig"]["audioTranscriptionConfig"]


def test_speaker_turns_become_absolute_transcript_segments(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, confirmed_direct_gemini: None
) -> None:
    payload = {
        "candidates": [
            {
                "content": {
                    "parts": [
                        _turn("spk:0", "Wie war der Ablauf?", "1.250s", "2.500s"),
                        {"text": "hidden", "thought": True},
                        _turn("spk:1", "Er war klar strukturiert.", "3s", "4.750s"),
                        {"text": "Ohne Zeitangaben"},
                    ]
                }
            }
        ]
    }
    segments, _ = _transcribe(monkeypatch, tmp_path, payload)
    assert segments == [
        {"speaker": "S1", "start_ms": 601_250, "end_ms": 602_500, "text": "Wie war der Ablauf?"},
        {
            "speaker": "S2",
            "start_ms": 603_000,
            "end_ms": 604_750,
            "text": "Er war klar strukturiert.",
        },
        {"speaker": "S3", "start_ms": 600_000, "end_ms": 600_000, "text": "Ohne Zeitangaben"},
    ]


def test_speakers_are_numbered_in_order_of_first_appearance(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, confirmed_direct_gemini: None
) -> None:
    payload = {
        "candidates": [
            {
                "content": {
                    "parts": [
                        _turn("Speaker B", "Zuerst spricht B", "0s", "1s"),
                        _turn("Speaker A", "Dann spricht A", "1s", "2s"),
                        _turn("Speaker B", "Wieder B", "2s", "3s"),
                    ]
                }
            }
        ]
    }
    segments, _ = _transcribe(monkeypatch, tmp_path, payload, offset_ms=0)
    assert [segment["speaker"] for segment in segments] == ["S1", "S2", "S1"]


def test_each_parts_speakers_get_labels_of_their_own() -> None:
    first = [
        {"speaker": "S1", "start_ms": 0, "end_ms": 1_000, "text": "a"},
        {"speaker": "S2", "start_ms": 1_000, "end_ms": 2_000, "text": "b"},
        {"speaker": "S1", "start_ms": 2_000, "end_ms": 3_000, "text": "c"},
    ]
    second = [
        {"speaker": "S1", "start_ms": 600_000, "end_ms": 601_000, "text": "d"},
        {"speaker": "S2", "start_ms": 601_000, "end_ms": 602_000, "text": "e"},
    ]
    separated = separate_chunk_speakers([first, second])
    assert [[segment["speaker"] for segment in chunk] for chunk in separated] == [
        ["S1", "S2", "S1"],
        ["S3", "S4"],
    ]
    assert second[0]["speaker"] == "S1"
    many = [[{"speaker": f"S{n}", "text": "x"} for n in range(1, 9)] for _ in range(13)]
    assert separate_chunk_speakers(many)[-1][-1]["speaker"] == "S99"


def test_transcription_usage_is_recorded_at_the_transcription_tariff(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, confirmed_direct_gemini: None
) -> None:
    payload = {
        "usageMetadata": {
            "serviceTier": "standard",
            "promptTokenCount": 15_000,
            "candidatesTokenCount": 1_700,
            "totalTokenCount": 16_700,
        },
        "candidates": [{"content": {"parts": [_turn("spk:0", "Guten Tag", "0s", "1s")]}}],
    }
    projected: list[float] = []
    recorded: list[tuple[str, str, float, str]] = []
    _transcribe(
        monkeypatch,
        tmp_path,
        payload,
        before_request=projected.append,
        on_cost=lambda *args: recorded.append(args),
    )
    expected = cost_usd(MODEL, 15_000, 1_700)
    assert expected == pytest.approx(15_000 * 1.25 / 1e6 + 1_700 * 7.5 / 1e6)
    assert recorded == [("interview_transcription", MODEL, pytest.approx(expected), "gemini_usage")]
    assert projected == [_projected_transcription_cost(MODEL)]
    assert projected[0] >= expected


def test_a_transcription_without_turns_fails_honestly(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, confirmed_direct_gemini: None
) -> None:
    with pytest.raises(TranscriptionError, match="no transcript"):
        _transcribe(monkeypatch, tmp_path, {"candidates": [{"content": {"parts": []}}]})
