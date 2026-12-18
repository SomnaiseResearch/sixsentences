"""Passage translation and claim verification steps."""

from typing import Any

import httpx
from sqlalchemy.orm import Session

from sixsentences_server.agent.search_query import formulate_search_query
from sixsentences_server.chat.limits import TOOL_RESULTS
from sixsentences_server.chat.model_json import _extract_json_object
from sixsentences_server.chat.output.evidence import _evidence_texts
from sixsentences_server.chat.types import ToolStep
from sixsentences_server.config import get_settings
from sixsentences_server.connectors.openalex import OpenAlexClient, OpenAlexError
from sixsentences_server.core.db import Run
from sixsentences_server.core.models import WorkRecord
from sixsentences_server.llm.base import LLMConfigError, TaskType
from sixsentences_server.llm.pool import LLMPool

_TRANSLATE_SYSTEM = (
    "You are a faithful translator for a researcher reading a paper. Translate "
    "the passage into the target language, preserving meaning, technical terms "
    "and tone. Output ONLY the translation — no preamble, no notes, no "
    "explanation, no quotes around it. Do not summarize, do not add or drop "
    "content. If a term has an established rendering in the field, use it."
)


def _translate_text(pool: LLMPool, text: str, target_language: str) -> str | None:
    """Translate one passage. Returns the translation, or None on failure."""
    if not text.strip():
        return None
    try:
        response = pool.complete(
            TaskType.CHAT,
            system=_TRANSLATE_SYSTEM,
            prompt=f"Target language: {target_language}\n\nPassage:\n{text[:4000]}",
            max_tokens=1500,
        )
    except Exception:  # noqa: BLE001
        return None
    out = response.text.strip()
    return out or None


_VERIFY_CLAIM_SYSTEM = (
    "You are an evidence auditor. Verify exactly one concrete claim against "
    "the supplied research sources. Do not use memory. Separate absence of "
    "evidence from contradiction. Respond with STRICT JSON only: "
    '{"verdict":"supported"|"contradicted"|"mixed"|"insufficient",'
    '"confidence":"high"|"medium"|"low","rationale":"<2 concise sentences>",'
    '"evidence":[{"work_id":"<provided source id>","stance":"supports"|"contradicts"|'
    '"context","reason":"<one evidence-specific sentence>"}]}. '
    "Only use work ids supplied below. 'supported' requires clear direct "
    "support; 'contradicted' requires direct contrary evidence; 'mixed' "
    "requires both; otherwise use 'insufficient'."
)


def _verify_claim_step(
    session: Session,
    run: Run,
    pool: LLMPool,
    claim: str,
    reason: str,
    available: list[WorkRecord],
) -> tuple[ToolStep, list[WorkRecord]]:
    """Verify a claim against run evidence plus a bounded academic top-up."""
    claim = " ".join(claim.split())[:1200]
    candidates = list(available[:8])
    known = {work.id for work in candidates}
    settings = get_settings()
    try:
        found = OpenAlexClient(
            mailto=settings.openalex_mailto, api_key=settings.openalex_api_key
        ).search(
            formulate_search_query(claim, pool, surface="academic"),
            limit=TOOL_RESULTS,
        )
    except (OpenAlexError, httpx.HTTPError):
        found = []
    for work in found:
        if work.id not in known:
            candidates.append(work)
            known.add(work.id)
        if len(candidates) >= 10:
            break
    step = ToolStep(tool="verify_claim", query=claim, reason=reason)
    if not claim or not candidates:
        step.results = [
            {
                "claim": claim,
                "verdict": "insufficient",
                "confidence": "low",
                "rationale": "No usable research evidence was available for this claim.",
                "evidence": [],
            }
        ]
        return step, found
    evidence_by_id = _evidence_texts(session, run.id, candidates)
    blocks = []
    for work in candidates:
        body = evidence_by_id.get(work.id, "")[:4000]
        blocks.append(
            f"[{work.id}] {work.title} ({work.year or 'n.d.'}; {work.venue or 'venue unknown'})"
            f"\n{body}"
        )
    result: dict[str, Any] | None = None
    try:
        response = pool.complete(
            TaskType.CLAIM_VERIFICATION,
            system=_VERIFY_CLAIM_SYSTEM,
            prompt=f"CLAIM:\n{claim}\n\nSOURCES:\n\n" + "\n\n".join(blocks),
            max_tokens=1000,
        )
        result = _extract_json_object(response.text)
    except (LLMConfigError, ValueError):
        result = None
    allowed_verdicts = {"supported", "contradicted", "mixed", "insufficient"}
    allowed_stances = {"supports", "contradicts", "context"}
    raw_evidence = result.get("evidence", []) if isinstance(result, dict) else []
    evidence_rows: list[dict[str, Any]] = []
    by_id = {work.id: work for work in candidates}
    for item in raw_evidence[:8] if isinstance(raw_evidence, list) else []:
        if not isinstance(item, dict):
            continue
        work_id = str(item.get("work_id") or "")
        stance = str(item.get("stance") or "context")
        if work_id not in by_id or stance not in allowed_stances:
            continue
        work = by_id[work_id]
        evidence_rows.append(
            {
                "work_id": work.id,
                "title": work.title,
                "year": work.year,
                "venue": work.venue,
                "stance": stance,
                "reason": str(item.get("reason") or "")[:400],
            }
        )
    verdict = str(result.get("verdict") or "insufficient") if result else "insufficient"
    if verdict not in allowed_verdicts:
        verdict = "insufficient"
    stances = {row["stance"] for row in evidence_rows}
    ungrounded_verdict = (
        (verdict == "supported" and "supports" not in stances)
        or (verdict == "contradicted" and "contradicts" not in stances)
        or (verdict == "mixed" and not {"supports", "contradicts"}.issubset(stances))
    )
    if ungrounded_verdict:
        verdict = "insufficient"
    confidence = str(result.get("confidence") or "low") if result else "low"
    if confidence not in ("high", "medium", "low"):
        confidence = "low"
    step.results = [
        {
            "claim": claim,
            "verdict": verdict,
            "confidence": confidence,
            "rationale": (
                str(result.get("rationale") or "Evidence was insufficient.")[:700]
                if result
                else "Evidence was insufficient."
            ),
            "evidence": evidence_rows,
        }
    ]
    return step, found
