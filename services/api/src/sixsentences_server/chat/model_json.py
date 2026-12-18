"""Read JSON objects from model output that may wrap them in prose or code fences."""

import json
from typing import Any


def _extract_json_object(text: str) -> dict[str, Any] | None:
    """Parse the decision JSON even when the model wraps it in prose/fences."""
    raw = text.strip()
    if raw.startswith("```"):
        raw = raw.strip("`").removeprefix("json").strip()
    try:
        data = json.loads(raw)
        return data if isinstance(data, dict) else None
    except ValueError:
        pass
    start, end = raw.find("{"), raw.rfind("}")
    if start == -1 or end <= start:
        return None
    try:
        data = json.loads(raw[start : end + 1])
    except ValueError:
        return None
    return data if isinstance(data, dict) else None
