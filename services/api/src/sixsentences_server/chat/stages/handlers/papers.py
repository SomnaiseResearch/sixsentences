"""Round handlers for single papers: reading, citing, opening, saving, comparing."""

from sixsentences_server.acquisition.upload import is_verified_work_id
from sixsentences_server.chat.sources.reader import _requested_reader_work_id
from sixsentences_server.chat.sources.works import _enrich_unverified_work, _work_record
from sixsentences_server.chat.stages.state import (
    NEXT_ROUND,
    STOP_ROUNDS,
    RoundOutcome,
    ToolLoopState,
    ToolRound,
    TurnContext,
    TurnRequest,
)
from sixsentences_server.chat.tools.papers import (
    _cite_step,
    _read_paper_step,
    _save_paper_step,
    _show_paper_step,
)
from sixsentences_server.chat.tools.steps import _finish_tool_step_live, _start_tool_step_live
from sixsentences_server.chat.turns import _chat_message_payload
from sixsentences_server.chat.types import ToolStep
from sixsentences_server.core.db import ChatMessageRow
from sixsentences_server.core.evidence_type import filter_primary_research
from sixsentences_server.reporting.exports import works_for_run


def handle_read_paper(
    request: TurnRequest, context: TurnContext, state: ToolLoopState, tool_round: ToolRound
) -> RoundOutcome:
    """Pull up the full record of one known paper; stop the rounds if it is unknown."""

    work_id = str(tool_round.decision.get("work_id", "")).strip()
    pool_of_works = {w.id: w for w in works_for_run(request.session, request.run.id)}
    pool_of_works.update({w.id: w for w in state.extra_works})
    target = pool_of_works.get(work_id)
    if target is None:
        return STOP_ROUNDS
    pending_row = _start_tool_step_live(
        request.session,
        request.run,
        tool_round.tool,
        work_id,
        tool_round.reason,
        tool_round.round_index + 1,
    )
    step, _pages = _read_paper_step(request.session, request.run, work_id, tool_round.reason)
    step.iteration = tool_round.round_index + 1
    state.steps.append(step)
    if target.id not in {w.id for w in context.works} | {w.id for w in state.extra_works}:
        state.extra_works.append(target)
    _finish_tool_step_live(request.session, pending_row, step, iteration=tool_round.round_index + 1)
    return NEXT_ROUND  # stored full text enters the synthesis context below


def handle_cite(
    request: TurnRequest, context: TurnContext, state: ToolLoopState, tool_round: ToolRound
) -> RoundOutcome:
    """Build a citation card for the requested or first work; stop when none can be cited."""

    cite_id = str(tool_round.decision.get("work_id", "")).strip()
    pool_works = context.works + state.extra_works
    target = next((w for w in pool_works if w.id == cite_id), None)
    if target is None and cite_id:
        target = _work_record(request.session, cite_id)
    if target is None and pool_works:
        target = pool_works[0]
    if target is not None and not is_verified_work_id(target.id):
        # Never export a private upload title. Only a strong public
        # identifier already stored on the work may be resolved.
        target, _, enrich_steps = _enrich_unverified_work(request.session, target)
        for enrich_step in enrich_steps:
            state.steps.append(enrich_step)
            request.session.add(
                ChatMessageRow(
                    org_id=request.run.org_id,
                    run_id=request.run.id,
                    role="tool",
                    content=enrich_step.summary,
                    payload=_chat_message_payload(enrich_step.model_dump()),
                )
            )
        request.session.commit()
    cited = _cite_step(
        request.session, request.run, pool_works, cite_id, tool_round.reason, target=target
    )
    if cited is None:
        return STOP_ROUNDS
    step, card_payload = cited
    state.steps.append(step)
    request.session.add(
        ChatMessageRow(
            org_id=request.run.org_id,
            run_id=request.run.id,
            role="tool",
            content=step.summary,
            payload=_chat_message_payload({**step.model_dump(), **card_payload}),
        )
    )
    request.session.commit()
    state.tools.pop("cite", None)  # one card per turn
    return NEXT_ROUND  # the closing answer points at the card


def handle_show_paper(
    request: TurnRequest, context: TurnContext, state: ToolLoopState, tool_round: ToolRound
) -> RoundOutcome:
    """Open a paper in the reader with highlights; stop the rounds without a paper to open."""

    work_id = str(tool_round.decision.get("work_id", "")).strip()
    if not work_id:
        work_id = _requested_reader_work_id(
            request.session,
            request.run,
            request.question,
            context.works + state.extra_works,
        )
    if not work_id:
        return STOP_ROUNDS
    pending_row = _start_tool_step_live(
        request.session,
        request.run,
        tool_round.tool,
        work_id,
        tool_round.reason,
        tool_round.round_index + 1,
    )
    step, panel = _show_paper_step(
        request.session,
        request.run,
        request.pool,
        work_id,
        str(tool_round.decision.get("focus", "")).strip() or request.question,
        tool_round.reason,
        acquirer=request.acquirer,
    )
    state.steps.append(step)
    _finish_tool_step_live(
        request.session,
        pending_row,
        step,
        iteration=tool_round.round_index + 1,
        extra_payload=panel or {},
    )
    state.tools.pop("show_paper", None)  # one reader panel per turn
    return NEXT_ROUND  # the closing answer walks through the highlights


def handle_save_paper(
    request: TurnRequest, context: TurnContext, state: ToolLoopState, tool_round: ToolRound
) -> RoundOutcome:
    """Save a paper with its full text to the Library; stop the rounds without a work id."""

    work_id = str(tool_round.decision.get("work_id", "")).strip()
    if not work_id:
        return STOP_ROUNDS
    pending_row = _start_tool_step_live(
        request.session,
        request.run,
        tool_round.tool,
        work_id,
        tool_round.reason,
        tool_round.round_index + 1,
    )
    step, saved = _save_paper_step(
        request.session,
        request.run,
        work_id,
        tool_round.reason,
        acquirer=request.acquirer,
    )
    state.steps.append(step)
    _finish_tool_step_live(
        request.session,
        pending_row,
        step,
        iteration=tool_round.round_index + 1,
        extra_payload=saved or {},
    )
    state.tools.pop("save_paper", None)
    return NEXT_ROUND


def handle_compare_papers(
    request: TurnRequest, context: TurnContext, state: ToolLoopState, tool_round: ToolRound
) -> RoundOutcome:
    """Compare two or three known primary papers; stop the rounds when fewer qualify."""

    ids = [str(x).strip() for x in (tool_round.decision.get("work_ids") or []) if str(x).strip()][
        :3
    ]
    if len(ids) < 2:
        return STOP_ROUNDS
    pool_of_works = {w.id: w for w in works_for_run(request.session, request.run.id)}
    pool_of_works.update({w.id: w for w in state.extra_works})
    targets = []
    for wid in ids:
        candidate = pool_of_works.get(wid) or _work_record(request.session, wid)
        if candidate is not None:
            targets.append(candidate)
    targets, _omitted_secondary = filter_primary_research(
        f"{request.run.question}\n{request.question}", targets
    )
    if len(targets) < 2:
        return STOP_ROUNDS
    step = ToolStep(
        tool="compare_papers",
        query=" vs ".join(t.id for t in targets),
        reason=tool_round.reason,
        results=[
            {
                "id": t.id,
                "title": t.title,
                "year": t.year,
                "venue": t.venue,
                "doi": t.doi,
                "cited_by_count": t.cited_by_count,
                "authors": t.authors[:6],
                "abstract": (t.abstract or "")[:2000],
            }
            for t in targets
        ],
    )
    state.steps.append(step)
    known_ids = {w.id for w in context.works} | {w.id for w in state.extra_works}
    state.extra_works.extend(t for t in targets if t.id not in known_ids)
    request.session.add(
        ChatMessageRow(
            org_id=request.run.org_id,
            run_id=request.run.id,
            role="tool",
            content=step.summary,
            payload=_chat_message_payload(step.model_dump()),
        )
    )
    request.session.commit()
    return NEXT_ROUND  # the answer weighs them against each other
