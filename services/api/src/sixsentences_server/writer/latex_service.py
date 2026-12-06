"""HTTP client for the standalone LaTeX compile service (services/latex).

The service compiles a prepared project tree with Tectonic and answers SyncTeX
lookups. This module moves bytes and validates every answer; turning outcomes
into Writer results stays in ``writer.service`` beside the local engine path.
"""

from __future__ import annotations

import base64
import binascii
import math
import time
import uuid
from collections.abc import Callable, Mapping
from concurrent.futures import Future, ThreadPoolExecutor, wait
from dataclasses import dataclass
from typing import Any

import httpx

POLL_SECONDS = 0.25
CANCEL_GRACE_SECONDS = 5.0
_CONNECT_TIMEOUT_SECONDS = 10.0
_RESPONSE_SLACK_SECONDS = 60.0
_SYNCTEX_TIMEOUT_SECONDS = 30.0
_COMPILE_ERRORS = frozenset(
    {"", "failed", "timeout", "cancelled", "engine_missing", "invalid_project"}
)


class LatexServiceError(RuntimeError):
    """The service is unreachable or answered outside its contract."""


class LatexServiceBusyError(LatexServiceError):
    """Every compile slot stayed busy for the service's queue timeout."""


class SynctexMissingError(LatexServiceError):
    """The service has no SyncTeX utility installed."""


@dataclass(frozen=True)
class ServiceCompile:
    """One compile outcome reported by the service.

    ``error`` carries the service's error code (empty on success).
    ``cancel_requested`` is set when the caller's cancel check stopped the
    compilation, as opposed to a cancellation the service decided itself.
    """

    error: str
    log: str = ""
    pdf: bytes | None = None
    synctex: bytes | None = None
    cancel_requested: bool = False


def compile_project(
    base_url: str,
    files: Mapping[str, bytes],
    *,
    timeout_seconds: int,
    cancel_check: Callable[[], bool] | None = None,
    http: httpx.Client | None = None,
) -> ServiceCompile:
    """Compile a prepared project tree on the service.

    With ``cancel_check`` the request runs in a worker thread while this
    thread polls the callback; a positive check cancels the compilation on the
    service. A response that never arrives also cancels it there before
    returning.
    """

    if cancel_check is not None and cancel_check():
        return ServiceCompile(error="cancelled", cancel_requested=True)
    compile_id = uuid.uuid4().hex
    payload = {
        "id": compile_id,
        "files": [
            {"path": path, "data": base64.b64encode(data).decode("ascii")}
            for path, data in files.items()
        ],
        "timeout_seconds": timeout_seconds,
        "synctex": True,
    }
    timeout = httpx.Timeout(
        timeout_seconds + _RESPONSE_SLACK_SECONDS, connect=_CONNECT_TIMEOUT_SECONDS
    )
    client = http or _internal_client()
    try:
        response = _post_compile(client, base_url, compile_id, payload, timeout, cancel_check)
    except httpx.ReadTimeout:
        _cancel_once(client, base_url, compile_id)
        return ServiceCompile(error="timeout")
    except httpx.HTTPError as exc:
        raise LatexServiceError(f"the LaTeX service is unreachable ({type(exc).__name__})") from exc
    finally:
        if http is None:
            client.close()
    if response is None:
        return ServiceCompile(error="cancelled", cancel_requested=True)
    return _compile_outcome(response)


def synctex_forward(
    base_url: str,
    *,
    pdf: bytes,
    synctex: bytes,
    path: str,
    line: int,
    column: int,
    http: httpx.Client | None = None,
) -> dict[str, Any] | None:
    """Map a source location to the first matching PDF rectangle."""

    result = _synctex_query(
        base_url,
        "forward",
        {
            "pdf": base64.b64encode(pdf).decode("ascii"),
            "synctex": base64.b64encode(synctex).decode("ascii"),
            "path": path,
            "line": line,
            "column": column,
        },
        http,
    )
    if result is None:
        return None
    return {
        "page": _integer(result, "page"),
        "x": _number(result, "x"),
        "y": _number(result, "y"),
        "width": _number(result, "width"),
        "height": _number(result, "height"),
    }


def synctex_inverse(
    base_url: str,
    *,
    pdf: bytes,
    synctex: bytes,
    page: int,
    x: float,
    y: float,
    http: httpx.Client | None = None,
) -> dict[str, Any] | None:
    """Map a PDF coordinate in big points back to a project source line."""

    if not (math.isfinite(x) and math.isfinite(y)):
        return None
    result = _synctex_query(
        base_url,
        "inverse",
        {
            "pdf": base64.b64encode(pdf).decode("ascii"),
            "synctex": base64.b64encode(synctex).decode("ascii"),
            "page": page,
            "x": x,
            "y": y,
        },
        http,
    )
    if result is None:
        return None
    path = result.get("path")
    if not isinstance(path, str):
        raise LatexServiceError("unexpected SyncTeX result")
    return {"path": path, "line": _integer(result, "line"), "column": _integer(result, "column")}


def service_ready(base_url: str, *, http: httpx.Client | None = None) -> str | None:
    """Return None when the service answers /readyz, otherwise a short reason."""
    client = http or _internal_client()
    try:
        response = client.get(f"{base_url.rstrip('/')}/readyz", timeout=_CONNECT_TIMEOUT_SECONDS)
    except httpx.HTTPError as error:
        return f"unreachable ({type(error).__name__})"
    finally:
        if http is None:
            client.close()
    if response.status_code != 200:
        return f"not ready (HTTP {response.status_code})"
    return None


def _internal_client() -> httpx.Client:
    """A client for the internal service that never routes through a proxy."""

    return httpx.Client(trust_env=False, follow_redirects=False)


def _post_compile(
    client: httpx.Client,
    base_url: str,
    compile_id: str,
    payload: dict[str, Any],
    timeout: httpx.Timeout,
    cancel_check: Callable[[], bool] | None,
) -> httpx.Response | None:
    """Send the compile request; ``None`` means the cancel check fired."""

    url = f"{base_url}/v1/compile"
    if cancel_check is None:
        return client.post(url, json=payload, timeout=timeout)
    executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="latex-service")
    try:
        pending = executor.submit(client.post, url, json=payload, timeout=timeout)
        while not wait([pending], timeout=POLL_SECONDS).done:
            if cancel_check():
                _cancel_pending(client, base_url, compile_id, pending)
                return None
        return pending.result()
    finally:
        executor.shutdown(wait=False, cancel_futures=True)


def _cancel_pending(
    client: httpx.Client,
    base_url: str,
    compile_id: str,
    pending: Future[httpx.Response],
) -> None:
    """Cancel a compilation whose request is still in flight.

    The service answers 404 until it has read the request body, so the
    cancellation is repeated until it lands, the request ends or the grace
    period runs out.
    """

    deadline = time.monotonic() + CANCEL_GRACE_SECONDS
    while not pending.done() and time.monotonic() < deadline:
        try:
            response = client.delete(
                f"{base_url}/v1/compile/{compile_id}", timeout=_CONNECT_TIMEOUT_SECONDS
            )
        except httpx.HTTPError:
            return
        if response.status_code != 404:
            break
        wait([pending], timeout=POLL_SECONDS)
    wait([pending], timeout=max(0.0, deadline - time.monotonic()))


def _cancel_once(client: httpx.Client, base_url: str, compile_id: str) -> None:
    try:
        client.delete(f"{base_url}/v1/compile/{compile_id}", timeout=_CONNECT_TIMEOUT_SECONDS)
    except httpx.HTTPError:
        return


def _compile_outcome(response: httpx.Response) -> ServiceCompile:
    """Validate a compile response against the service contract."""

    if response.status_code == 503:
        raise LatexServiceBusyError("every LaTeX compile slot is busy")
    body = _json_object(response)
    error = body.get("error")
    log = body.get("log")
    if not isinstance(error, str) or error not in _COMPILE_ERRORS or not isinstance(log, str):
        raise LatexServiceError(f"unexpected compile response (HTTP {response.status_code})")
    if error == "invalid_project":
        return ServiceCompile(error=error, log=log)
    if response.status_code != 200:
        raise LatexServiceError(f"unexpected compile response (HTTP {response.status_code})")
    if error:
        return ServiceCompile(error=error, log=log)
    if body.get("ok") is not True:
        raise LatexServiceError("unexpected compile response (success without ok)")
    pdf = _decode(body.get("pdf"))
    if pdf is None:
        raise LatexServiceError("unexpected compile response (success without a PDF)")
    return ServiceCompile(error="", log=log, pdf=pdf, synctex=_decode(body.get("synctex")))


def _synctex_query(
    base_url: str, kind: str, payload: dict[str, Any], http: httpx.Client | None
) -> dict[str, Any] | None:
    client = http or _internal_client()
    try:
        response = client.post(
            f"{base_url}/v1/synctex/{kind}",
            json=payload,
            timeout=httpx.Timeout(_SYNCTEX_TIMEOUT_SECONDS, connect=_CONNECT_TIMEOUT_SECONDS),
        )
    except httpx.HTTPError as exc:
        raise LatexServiceError(f"the LaTeX service is unreachable ({type(exc).__name__})") from exc
    finally:
        if http is None:
            client.close()
    body = _json_object(response)
    if response.status_code == 503 and body.get("error") == "synctex_missing":
        raise SynctexMissingError("the SyncTeX utility is not installed")
    if response.status_code != 200 or "result" not in body:
        raise LatexServiceError(f"unexpected SyncTeX response (HTTP {response.status_code})")
    result = body["result"]
    if result is None:
        return None
    if not isinstance(result, dict):
        raise LatexServiceError("unexpected SyncTeX result")
    return result


def _json_object(response: httpx.Response) -> dict[str, Any]:
    try:
        body = response.json()
    except ValueError as exc:
        raise LatexServiceError(f"malformed response (HTTP {response.status_code})") from exc
    if not isinstance(body, dict):
        raise LatexServiceError(f"malformed response (HTTP {response.status_code})")
    return body


def _decode(value: object) -> bytes | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise LatexServiceError("malformed binary field")
    try:
        return base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise LatexServiceError("malformed binary field") from exc


def _integer(result: Mapping[str, Any], key: str) -> int:
    value = result.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        raise LatexServiceError("unexpected SyncTeX result")
    return value


def _number(result: Mapping[str, Any], key: str) -> float:
    value = result.get(key)
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise LatexServiceError("unexpected SyncTeX result")
    return float(value)
