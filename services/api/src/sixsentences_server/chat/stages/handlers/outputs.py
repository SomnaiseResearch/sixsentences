"""Round handlers that produce artefacts: exports, tables, translations, charts."""

from sixsentences_server.chat.editing.tables import _extract_data_table
from sixsentences_server.chat.intents import _chart_scope_for
from sixsentences_server.chat.output.claims import _translate_text
from sixsentences_server.chat.output.evidence import _evidence_texts
from sixsentences_server.chat.sources.works import _work_record
from sixsentences_server.chat.stages.state import (
    NEXT_ROUND,
    STOP_ROUNDS,
    RoundOutcome,
    ToolLoopState,
    ToolRound,
    TurnContext,
    TurnRequest,
)
from sixsentences_server.chat.tools.steps import _finish_tool_step_live, _start_tool_step_live
from sixsentences_server.chat.turns import _chat_message_payload
from sixsentences_server.chat.types import ToolStep
from sixsentences_server.chat.ui import CHART_KINDS, build_chart
from sixsentences_server.core.db import ChatMessageRow
from sixsentences_server.core.evidence_type import filter_primary_research
from sixsentences_server.reporting.exports import works_for_run


def handle_export_works(
    request: TurnRequest, context: TurnContext, state: ToolLoopState, tool_round: ToolRound
) -> RoundOutcome:
    """Offer the run's works as a citation file; stop the rounds when there is nothing."""

    fmt = str(tool_round.decision.get("format", "bibtex")).strip().lower()
    if fmt not in ("bibtex", "ris", "csl"):
        fmt = "bibtex"
    export_pool = works_for_run(
        request.session, request.run.id, included_only=True, org_id=request.run.org_id
    )
    included_only = bool(export_pool)
    if not export_pool:
        export_pool = works_for_run(request.session, request.run.id, org_id=request.run.org_id)
    if not export_pool:
        return STOP_ROUNDS
    step = ToolStep(
        tool="export_works",
        query=fmt,
        reason=tool_round.reason,
        results=[
            {
                "format": fmt,
                "count": len(export_pool),
                "included_only": included_only,
            }
        ],
    )
    state.steps.append(step)
    request.session.add(
        ChatMessageRow(
            org_id=request.run.org_id,
            run_id=request.run.id,
            role="tool",
            content=step.summary,
            payload=_chat_message_payload({**step.model_dump(), "kind": "export"}),
        )
    )
    request.session.commit()
    state.tools.pop("export_works", None)  # one download card per turn
    return NEXT_ROUND  # the closing answer points at the card


def handle_extract_data(
    request: TurnRequest, context: TurnContext, state: ToolLoopState, tool_round: ToolRound
) -> RoundOutcome:
    """Extract a grounded evidence table from the chosen works; stop when it fails."""

    requested = [
        str(c).strip() for c in (tool_round.decision.get("columns") or []) if str(c).strip()
    ][:8]
    wanted_ids = [
        str(x).strip() for x in (tool_round.decision.get("work_ids") or []) if str(x).strip()
    ]
    pool_of_works = {w.id: w for w in works_for_run(request.session, request.run.id)}
    pool_of_works.update({w.id: w for w in state.extra_works})
    if wanted_ids:
        table_works = []
        for wid in wanted_ids:
            candidate = pool_of_works.get(wid) or _work_record(request.session, wid)
            if candidate is not None:
                table_works.append(candidate)
    else:  # default to the run's included works, else the context works
        included = list(
            works_for_run(
                request.session, request.run.id, included_only=True, org_id=request.run.org_id
            )
        )
        table_works = included or list(context.works)
    table_works, _omitted_secondary = filter_primary_research(
        f"{request.run.question}\n{request.question}", table_works
    )
    pending_query = ", ".join(requested) or "extraction table"
    pending_row = _start_tool_step_live(
        request.session,
        request.run,
        tool_round.tool,
        pending_query,
        tool_round.reason,
        tool_round.round_index + 1,
    )
    if len(table_works) < 2:
        failed = ToolStep(
            tool=tool_round.tool,
            query=pending_query,
            reason=tool_round.reason,
            results=[{"error": "at least two grounded papers are required"}],
            status="failed",
        )
        state.steps.append(failed)
        _finish_tool_step_live(
            request.session, pending_row, failed, iteration=tool_round.round_index + 1
        )
        return STOP_ROUNDS
    evidence = _evidence_texts(request.session, request.run.id, table_works)
    table = _extract_data_table(
        request.pool,
        table_works,
        requested,
        evidence,
        objective=request.question,
    )
    if table is None:
        failed = ToolStep(
            tool=tool_round.tool,
            query=pending_query,
            reason=tool_round.reason,
            results=[{"error": "the evidence table could not be completed"}],
            status="failed",
        )
        state.steps.append(failed)
        _finish_tool_step_live(
            request.session, pending_row, failed, iteration=tool_round.round_index + 1
        )
        return STOP_ROUNDS
    step = ToolStep(
        tool="extract_data",
        query=pending_query,
        reason=tool_round.reason,
        results=[table],
    )
    state.steps.append(step)
    _finish_tool_step_live(
        request.session,
        pending_row,
        step,
        iteration=tool_round.round_index + 1,
        extra_payload={"kind": "table"},
    )
    state.tools.pop("extract_data", None)  # one table per turn
    return NEXT_ROUND  # the answer narrates what the table shows


def handle_translate_passage(
    request: TurnRequest, context: TurnContext, state: ToolLoopState, tool_round: ToolRound
) -> RoundOutcome:
    """Translate a passage or the marked one into a card; stop without text or result."""

    target_language = str(tool_round.decision.get("target_language", "")).strip() or "English"
    source = str(tool_round.decision.get("text", "")).strip()
    if not source and request.selection:  # fall back to the marked passage
        source = str(request.selection.get("quote", "")).strip()
    if not source:
        return STOP_ROUNDS  # nothing to translate
    pending_row = _start_tool_step_live(
        request.session,
        request.run,
        tool_round.tool,
        target_language,
        tool_round.reason,
        tool_round.round_index + 1,
    )
    translation = _translate_text(request.pool, source, target_language)
    if translation is None:
        failed = ToolStep(
            tool=tool_round.tool,
            query=target_language,
            reason=tool_round.reason,
            results=[{"error": "the passage could not be translated"}],
            status="failed",
        )
        _finish_tool_step_live(
            request.session, pending_row, failed, iteration=tool_round.round_index + 1
        )
        return STOP_ROUNDS
    step = ToolStep(
        tool="translate_passage",
        query=target_language,
        reason=tool_round.reason,
        results=[
            {
                "target_language": target_language,
                "original": source[:2000],
                "translation": translation[:2000],
            }
        ],
    )
    state.steps.append(step)
    _finish_tool_step_live(
        request.session,
        pending_row,
        step,
        iteration=tool_round.round_index + 1,
        extra_payload={"kind": "translation"},
    )
    state.tools.pop("translate_passage", None)  # one translation per turn
    return NEXT_ROUND  # the answer can add brief context around the translation


def handle_show_chart(
    request: TurnRequest, context: TurnContext, state: ToolLoopState, tool_round: ToolRound
) -> RoundOutcome:
    """Draw an analytical chart of the run's works; stop the rounds for an unknown chart."""

    kind = str(tool_round.decision.get("chart", "")).strip()
    if kind not in CHART_KINDS:
        return STOP_ROUNDS
    scope = (
        str(tool_round.decision.get("scope") or _chart_scope_for(request.question)).strip().lower()
    )
    if scope not in {"all", "included", "excluded", "unsure"}:
        scope = _chart_scope_for(request.question)
    chart, summary = build_chart(kind, request.session, request.run, scope=scope)
    step = ToolStep(
        tool="show_chart",
        query=f"{kind}:{scope}",
        reason=tool_round.reason,
        results=[summary],
        status="completed" if chart is not None else "failed",
    )
    state.steps.append(step)
    payload = {**step.model_dump(), **chart.payload()} if chart else step.model_dump()
    request.session.add(
        ChatMessageRow(
            org_id=request.run.org_id,
            run_id=request.run.id,
            role="tool",
            content=step.summary,
            payload=_chat_message_payload(payload),
        )
    )
    request.session.commit()
    return NEXT_ROUND  # the closing answer narrates the chart or its honest limitation
