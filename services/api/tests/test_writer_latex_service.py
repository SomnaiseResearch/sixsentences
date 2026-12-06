"""Writer compilation and SyncTeX through the standalone LaTeX service."""

from __future__ import annotations

import base64
import gzip
import json
import re
import subprocess
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import ValidationError

from sixsentences_server.config import Settings, get_settings
from sixsentences_server.llm.base import LLMCancelledError
from sixsentences_server.writer import latex_service
from sixsentences_server.writer.service import (
    SynctexUnavailableError,
    compile_document,
    parse_errors,
    synctex_forward,
    synctex_inverse,
)

SERVICE = "http://latex.test"
MAIN = (
    "\\documentclass{article}\n\\usepackage{graphicx}\n\\begin{document}\n"
    "\\includegraphics{plot}\n\\end{document}\n"
)
Handler = Callable[[httpx.Request], httpx.Response]


def _client(handler: Handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _outcome(error: str, log: str = "", **fields: Any) -> dict[str, Any]:
    return {
        "ok": error == "",
        "pdf": None,
        "synctex": None,
        "log": log,
        "exit_code": None,
        "duration_ms": 3,
        "error": error,
        **fields,
    }


def _compile_remote(handler: Handler, **kwargs: Any) -> Any:
    return compile_document(
        MAIN, "", command="tectonic", service_url=SERVICE, http=_client(handler), **kwargs
    )


def test_service_receives_the_prepared_project_tree() -> None:
    seen: dict[str, Any] = {}
    synctex = gzip.compress(b"Input:1:main.tex\n")

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json=_outcome(
                "", "note: Writing main.pdf\n", pdf=_b64(b"%PDF-1.7"), synctex=_b64(synctex)
            ),
        )

    result = compile_document(
        MAIN,
        "@book{knuth, title={The TeXbook}}\n",
        command="tectonic",
        files={"figs/plot.png": b"\x89PNG"},
        text_files={"chapters/intro.tex": "Intro", "../escape.tex": "outside"},
        service_url=SERVICE + "/",
        http=_client(handler),
    )

    assert result.ok
    assert result.pdf == b"%PDF-1.7"
    assert result.synctex == synctex
    assert result.errors == []
    assert result.log_tail == "note: Writing main.pdf\n"
    assert seen["url"] == f"{SERVICE}/v1/compile"
    body = seen["body"]
    assert re.fullmatch(r"[0-9a-f]{32}", body["id"])
    assert body["timeout_seconds"] == 300
    assert body["synctex"] is True
    files = {item["path"]: base64.b64decode(item["data"]) for item in body["files"]}
    assert set(files) == {
        "main.tex",
        "references.bib",
        "chapters/intro.tex",
        "figs/plot.png",
        "plot.png",
    }
    main = files["main.tex"].decode()
    assert "\\includegraphics{plot.png}" in main
    assert "\\DeclareGraphicsExtensions{.pdf,.png,.jpg,.jpeg}\n\\begin{document}" in main
    assert files["references.bib"] == b"@book{knuth, title={The TeXbook}}\n"
    assert files["plot.png"] == files["figs/plot.png"] == b"\x89PNG"


def test_service_failure_log_becomes_friendly_errors() -> None:
    log = (
        "! Undefined control sequence.\nl.12 \\foo\n\n"
        "error: main.tex:12: Undefined control sequence\n" + "x" * 3000
    )

    result = _compile_remote(
        lambda _request: httpx.Response(200, json=_outcome("failed", log, exit_code=1))
    )

    assert not result.ok
    assert result.errors == parse_errors(log)
    assert result.errors[0] == {"line": 12, "message": "Undefined control sequence."}
    assert result.log_tail == log[-2000:]


def test_service_failure_without_parseable_errors_points_to_the_log() -> None:
    result = _compile_remote(
        lambda _request: httpx.Response(200, json=_outcome("failed", "opaque output"))
    )

    assert result.errors == [{"line": None, "message": "Compilation failed; see the log."}]
    assert result.log_tail == "opaque output"


def test_service_timeout_and_missing_engine_match_the_local_engine(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    local_missing = compile_document(
        MAIN, "", command=str(tmp_path / "missing" / "tectonic"), service_url=""
    )

    def time_out(argv: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        raise subprocess.TimeoutExpired(argv, 42)

    monkeypatch.setattr(subprocess, "run", time_out)
    local_timeout = compile_document(
        MAIN, "", command="tectonic", timeout_seconds=42, service_url=""
    )
    requested: list[int] = []

    def timeout_handler(request: httpx.Request) -> httpx.Response:
        requested.append(json.loads(request.content)["timeout_seconds"])
        return httpx.Response(200, json=_outcome("timeout", "partial log"))

    remote_timeout = _compile_remote(timeout_handler, timeout_seconds=42)
    remote_missing = _compile_remote(
        lambda _request: httpx.Response(200, json=_outcome("engine_missing", "not found"))
    )

    assert requested == [42]
    assert remote_timeout == local_timeout
    assert remote_timeout.errors == [{"line": None, "message": "Compilation timed out after 42s."}]
    assert remote_missing == local_missing
    assert remote_missing.log_tail == "engine not found"


@pytest.mark.parametrize(
    ("respond", "message", "log_tail"),
    [
        (
            lambda request: httpx.Response(
                400, json=_outcome("invalid_project", 'file path "a\\\\b" contains a backslash')
            ),
            'The LaTeX compile service rejected the project: file path "a\\\\b" contains a backslash',
            'file path "a\\\\b" contains a backslash',
        ),
        (
            lambda request: httpx.Response(
                503, headers={"Retry-After": "5"}, json=_outcome("busy", "slots busy")
            ),
            "The LaTeX compile service is busy. Compile again in a moment.",
            "compile service busy",
        ),
        (
            lambda request: httpx.Response(200, json=_outcome("cancelled")),
            "The compilation was interrupted. Compile again.",
            "compile interrupted",
        ),
        (
            lambda request: httpx.Response(500, json=_outcome("failed", "internal")),
            "The LaTeX compile service is unavailable. Compile again shortly.",
            "compile service unavailable",
        ),
        (
            lambda request: httpx.Response(200, text="<html>proxy error</html>"),
            "The LaTeX compile service is unavailable. Compile again shortly.",
            "compile service unavailable",
        ),
        (
            lambda request: httpx.Response(200, json=_outcome("", pdf="not base64!")),
            "The LaTeX compile service is unavailable. Compile again shortly.",
            "compile service unavailable",
        ),
        (
            lambda request: httpx.Response(200, json=_outcome("exploded")),
            "The LaTeX compile service is unavailable. Compile again shortly.",
            "compile service unavailable",
        ),
    ],
    ids=["invalid", "busy", "interrupted", "server-error", "not-json", "bad-pdf", "unknown-code"],
)
def test_service_rejections_become_actionable_errors(
    respond: Handler, message: str, log_tail: str
) -> None:
    result = _compile_remote(respond)

    assert not result.ok
    assert result.pdf is None
    assert result.errors == [{"line": None, "message": message}]
    assert result.log_tail == log_tail


@pytest.mark.parametrize(
    "failure",
    [httpx.ConnectError, httpx.ConnectTimeout, httpx.WriteTimeout, httpx.RemoteProtocolError],
)
def test_unreachable_service_is_reported_without_raising(failure: type[httpx.HTTPError]) -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise failure("no service", request=request)

    result = _compile_remote(refuse)

    assert result.errors == [
        {
            "line": None,
            "message": "The LaTeX compile service is unavailable. Compile again shortly.",
        }
    ]
    assert result.log_tail == "compile service unavailable"


def test_default_client_ignores_proxy_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HTTP_PROXY", "http://proxy.invalid:3128")
    monkeypatch.setenv("ALL_PROXY", "http://proxy.invalid:3128")
    client = latex_service._internal_client()
    try:
        assert client.trust_env is False
        assert client.follow_redirects is False
    finally:
        client.close()


def test_cancel_check_cancels_the_compile_on_the_service() -> None:
    started = threading.Event()
    deleted = threading.Event()
    seen: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            seen["id"] = json.loads(request.content)["id"]
            started.set()
            assert deleted.wait(5)
            return httpx.Response(200, json=_outcome("cancelled"))
        seen["deleted"] = request.url.path
        deleted.set()
        return httpx.Response(204)

    with pytest.raises(LLMCancelledError, match="compilation cancelled"):
        _compile_remote(handler, cancel_check=started.is_set)

    assert seen["deleted"] == f"/v1/compile/{seen['id']}"


def test_cancel_is_repeated_until_the_service_has_registered_the_compile() -> None:
    started = threading.Event()
    released = threading.Event()
    attempts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            started.set()
            assert released.wait(5)
            return httpx.Response(200, json=_outcome("cancelled"))
        attempts.append(request.url.path)
        if len(attempts) < 3:
            return httpx.Response(404, json={"error": "not_found", "message": "unknown"})
        released.set()
        return httpx.Response(204)

    with pytest.raises(LLMCancelledError):
        _compile_remote(handler, cancel_check=started.is_set)

    assert len(attempts) == 3


def test_cancelled_before_sending_makes_no_request() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"unexpected request {request.method} {request.url}")

    with pytest.raises(LLMCancelledError):
        _compile_remote(handler, cancel_check=lambda: True)


def test_client_timeout_cancels_the_compile_on_the_service() -> None:
    deleted: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            raise httpx.ReadTimeout("no answer", request=request)
        deleted.append(request.url.path)
        return httpx.Response(204)

    result = _compile_remote(handler, timeout_seconds=7)

    assert result.errors == [{"line": None, "message": "Compilation timed out after 7s."}]
    assert result.log_tail == "timeout"
    assert len(deleted) == 1 and deleted[0].startswith("/v1/compile/")


def test_configured_service_url_is_the_default(monkeypatch: pytest.MonkeyPatch) -> None:
    urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        urls.append(str(request.url))
        return httpx.Response(200, json=_outcome("", pdf=_b64(b"%PDF")))

    monkeypatch.setenv("SIX_LATEX_SERVICE_URL", "http://latex:8080/")
    get_settings.cache_clear()
    try:
        result = compile_document(MAIN, "", command="tectonic", http=_client(handler))
    finally:
        get_settings.cache_clear()

    assert result.ok
    assert urls == ["http://latex:8080/v1/compile"]


def test_empty_service_url_keeps_the_local_engine(monkeypatch: pytest.MonkeyPatch) -> None:
    def no_http(request: httpx.Request) -> httpx.Response:
        raise AssertionError("the local engine path must not call the service")

    def fake_run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        Path(str(kwargs["cwd"]), "main.pdf").write_bytes(b"%PDF-local")
        return subprocess.CompletedProcess(argv, 0, "local log", "")

    monkeypatch.setattr(subprocess, "run", fake_run)

    result = compile_document(MAIN, "", command="tectonic", service_url="", http=_client(no_http))

    assert result.ok
    assert result.pdf == b"%PDF-local"
    assert result.log_tail == "local log\n"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("", ""),
        ("  http://latex:8080/ ", "http://latex:8080"),
        ("https://latex.internal", "https://latex.internal"),
    ],
)
def test_latex_service_url_setting_is_normalized(value: str, expected: str) -> None:
    assert Settings(latex_service_url=value).latex_service_url == expected


@pytest.mark.parametrize(
    "value", ["ftp://latex", "latex:8080", "http://user:secret@latex.invalid", "http://latex/?a=1"]
)
def test_latex_service_url_setting_rejects_unsafe_values(value: str) -> None:
    with pytest.raises(ValidationError):
        Settings(latex_service_url=value)


def test_synctex_forward_through_the_service() -> None:
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["body"] = json.loads(request.content)
        return httpx.Response(
            200, json={"result": {"page": 2, "x": 72, "y": 100.5, "width": 300.0, "height": 9.5}}
        )

    result = synctex_forward(
        pdf=b"%PDF",
        synctex=b"sync",
        path="chapters/intro.tex",
        line=4,
        column=2,
        service_url=SERVICE,
        http=_client(handler),
    )

    assert result == {"page": 2, "x": 72.0, "y": 100.5, "width": 300.0, "height": 9.5}
    assert seen["url"] == f"{SERVICE}/v1/synctex/forward"
    assert seen["body"] == {
        "pdf": _b64(b"%PDF"),
        "synctex": _b64(b"sync"),
        "path": "chapters/intro.tex",
        "line": 4,
        "column": 2,
    }


def test_synctex_inverse_through_the_service() -> None:
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"result": {"path": "main.tex", "line": 12, "column": -1}})

    result = synctex_inverse(
        pdf=b"%PDF",
        synctex=b"sync",
        page=1,
        x=72.0,
        y=700.5,
        service_url=SERVICE,
        http=_client(handler),
    )

    assert result == {"path": "main.tex", "line": 12, "column": -1}
    assert seen["url"] == f"{SERVICE}/v1/synctex/inverse"
    assert seen["body"]["page"] == 1 and seen["body"]["x"] == 72.0 and seen["body"]["y"] == 700.5


def test_synctex_without_mapping_returns_none() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"result": None})

    assert (
        synctex_forward(
            pdf=b"p",
            synctex=b"s",
            path="main.tex",
            line=1,
            service_url=SERVICE,
            http=_client(handler),
        )
        is None
    )
    assert (
        synctex_inverse(
            pdf=b"p", synctex=b"s", page=1, x=1.0, y=1.0, service_url=SERVICE, http=_client(handler)
        )
        is None
    )


def test_synctex_inverse_skips_non_finite_coordinates() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("non-finite coordinates must not reach the service")

    assert (
        synctex_inverse(
            pdf=b"p",
            synctex=b"s",
            page=1,
            x=float("nan"),
            y=1.0,
            service_url=SERVICE,
            http=_client(handler),
        )
        is None
    )


@pytest.mark.parametrize(
    ("respond", "match"),
    [
        (
            lambda request: httpx.Response(
                503, json={"error": "synctex_missing", "message": "not installed"}
            ),
            "not installed",
        ),
        (
            lambda request: httpx.Response(503, json={"error": "busy", "message": "slots busy"}),
            "service is unavailable",
        ),
        (
            lambda request: httpx.Response(200, json={"result": {"page": "2"}}),
            "service is unavailable",
        ),
        (lambda request: httpx.Response(502, text="bad gateway"), "service is unavailable"),
    ],
    ids=["missing-utility", "busy", "malformed-result", "not-json"],
)
def test_synctex_service_failures_are_unavailable(respond: Handler, match: str) -> None:
    with pytest.raises(SynctexUnavailableError, match=match):
        synctex_forward(
            pdf=b"p",
            synctex=b"s",
            path="main.tex",
            line=1,
            service_url=SERVICE,
            http=_client(respond),
        )


def test_synctex_unreachable_service_is_unavailable() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    with pytest.raises(SynctexUnavailableError, match="service is unavailable"):
        synctex_inverse(
            pdf=b"p", synctex=b"s", page=1, x=1.0, y=1.0, service_url=SERVICE, http=_client(refuse)
        )


def test_client_validates_the_compile_contract() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_outcome("", pdf=None))

    with pytest.raises(latex_service.LatexServiceError, match="without a PDF"):
        latex_service.compile_project(
            SERVICE, {"main.tex": b"x"}, timeout_seconds=5, http=_client(handler)
        )
