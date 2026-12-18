"""Ask mode: a direct, literature-grounded answer instead of a systematic run.

When the user asks a question without selecting any run options, the product
behaves like an assistant, not a pipeline: a quick relevance search fetches a
small set of papers, the strong model writes a cited answer, and the whole
exchange lives in the run's chat thread. No protocol, no PRISMA, no screening —
and the UI shows no results section. Retrieved works are persisted as source
records so follow-up questions (the grounded chat) can keep citing them.
"""

import json
import logging
import re
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sixsentences_server.acquisition.upload import is_verified_work_id
from sixsentences_server.agent.actions import (
    CONTROL_WORKSPACE_ACTION_TYPES,
    bind_workspace_actions,
    control_only_workspace_actions,
    propose_workspace_actions,
    workspace_action_confirmation_text,
    workspace_action_types_requested,
    workspace_proposal_cost,
)
from sixsentences_server.agent.search_query import query_requires_formulation
from sixsentences_server.chat.discovery.constraints import (
    paper_discovery_constraints,
    paper_discovery_satisfying_works,
)
from sixsentences_server.chat.discovery.routing import (
    _multi_paper_followup_query,
    paper_discovery_followup_query,
    paper_discovery_has_clear_match,
)
from sixsentences_server.chat.discovery.topics import explicit_paper_discovery_request
from sixsentences_server.chat.editing.annotation import annotation_cost
from sixsentences_server.chat.editing.tables import _extract_data_table, table_output_chars
from sixsentences_server.chat.intents import _SHOW_PAPER_ASK, _library_inventory_request
from sixsentences_server.chat.knowledge import CAPABILITY_ASK
from sixsentences_server.chat.limits import RESEARCH_SEARCH_MAX, RESEARCH_SEARCH_MIN, WEB_SEARCH_MAX
from sixsentences_server.chat.output.answer_text import _strip_selfmade_citations, _tidy_citations
from sixsentences_server.chat.output.evidence import (
    _EVIDENCE_INSTRUCTION,
    _evidence_texts,
    _render_web_findings,
    _split_evidence,
    _web_evidence_texts,
)
from sixsentences_server.chat.sources.works import (
    _arxiv_discovery_from_tool_step,
    _attach_discovered_works,
    _enrich_unverified_work,
    _work_from_shared_url,
)
from sixsentences_server.chat.tools.catalog import _available_tools
from sixsentences_server.chat.tools.decision import _research_tool_call_limits
from sixsentences_server.chat.tools.execution import _run_quick_answer_research_agent
from sixsentences_server.chat.tools.papers import (
    _cite_step,
    _read_paper_step,
    _save_paper_step,
    _show_paper_step,
)
from sixsentences_server.chat.tools.search import _search_library_step
from sixsentences_server.chat.types import ToolStep
from sixsentences_server.chat.ui import build_chart, data_table
from sixsentences_server.chat.work_ids import _normalize_work_id
from sixsentences_server.config import get_settings
from sixsentences_server.connectors.websearch import WebSearchCallBudget
from sixsentences_server.core.db import ChatMessageRow, Org, Run, SourceRecordRow, WorkRow
from sixsentences_server.core.entitlements import (
    agent_tool_cost,
    charge_credits,
    check_capability,
    plan_for_org,
    question_settlement_cost,
)
from sixsentences_server.core.evidence_type import filter_primary_research
from sixsentences_server.core.locale import response_language_instruction
from sixsentences_server.core.models import ReviewProtocol, RunStatus, StageName, WorkRecord
from sixsentences_server.core.plans import Capability
from sixsentences_server.core.state import mark_failed, set_status
from sixsentences_server.core.textutil import strip_dashes
from sixsentences_server.llm.models import (
    ai_unavailable_message,
    resolve_chat_model,
    workspace_ai_available,
)
from sixsentences_server.llm.pool import LLMPool
from sixsentences_server.pipeline.ask.answer import (
    _answer_capability_question,
    _answer_within_budget,
    _ask_response_language,
    _table_candidates,
)
from sixsentences_server.pipeline.ask.attachments import _attached_documents, _attached_parts
from sixsentences_server.pipeline.ask.evidence import (
    _READ_SOURCES_HEADER,
    _WORKSPACE_PART,
    _focused_full_text_evidence,
    _read_block,
    _reader_part,
    _render_sources,
    _table_part,
    _web_parts,
)
from sixsentences_server.pipeline.ask.intents import (
    _COMPARE_WISH,
    _EXPLICIT_WEB_WISH,
    _OFFICIAL_SOURCE_WISH,
    _URL_IN_QUESTION,
)
from sixsentences_server.pipeline.ask.library import _attach_library_paper, _library_paper_request
from sixsentences_server.pipeline.ask.limits import _READ_EVIDENCE_CHARS, ASK_MAX_SOURCES
from sixsentences_server.pipeline.ask.persistence import (
    _lock_ask_for_finalization,
    _persist_ask_sources,
    _run_was_cancelled,
)
from sixsentences_server.pipeline.ask.planning import (
    _align_plan_with_workspace_outcome,
    _heuristic_plan,
    _plan_ask,
)
from sixsentences_server.pipeline.ask.prompts import ASK_SYSTEM
from sixsentences_server.pipeline.ask.search import (
    _assess_material,
    _quick_search,
    _reader_target,
    _research_followup_query,
    _search_query,
    _web_search_query,
)
from sixsentences_server.pipeline.ask_budget import (
    CHARS_PER_OUTPUT_TOKEN,
    AnswerBudget,
    capacity_message,
)
from sixsentences_server.pipeline.dedup import dedup_by_title, merge_same_study
from sixsentences_server.pipeline.run import RunRecorder, _attach_usage_sink
from sixsentences_server.ranking.scorer import rank_works
from sixsentences_server.reporting.exports import source_record_url
from sixsentences_server.verification.claims import verify_answer
from sixsentences_server.verification.nli import OVER_CAPACITY, LLMEntailmentChecker

_ID_PATTERN = re.compile(r"(?:W\d+|pubmed:[1-9]\d{0,11})", re.IGNORECASE)


def execute_ask(session: Session, run: Run, *, pool: LLMPool | None) -> None:
    """Run one ask-mode exchange; failures mark the run failed with a clear hint."""
    recorder = RunRecorder(session, run.org_id, run.id)
    if _run_was_cancelled(session, run):
        return
    if (run.config or {}).get("web_search"):
        # API preflight does not authorize a paid search after a downgrade.
        org = session.get(Org, run.org_id, populate_existing=True)
        if org is None:
            raise ValueError("Quick Answer workspace no longer exists")
        check_capability(org, Capability.DEEP_REVIEW)
    set_status(run, RunStatus.RUNNING)
    session.flush()
    if pool is None or not pool.has_strong():
        if not workspace_ai_available():
            logging.getLogger(__name__).warning(
                "quick answer %s failed: no AI model is configured; set SIX_GEMINI_API_KEY "
                "and SIX_GEMINI_DATA_PROCESSING_CONFIRMED=true",
                run.id,
            )
        mark_failed(run, ai_unavailable_message())
        return
    _attach_usage_sink(session, run, pool)

    # a question about the product itself never needs the literature: it
    # answers straight from the self-knowledge, no retrieval, no sources
    if CAPABILITY_ASK.search(run.question):
        _answer_capability_question(session, run, pool, recorder)
        return

    library_paper_requested = _library_paper_request(run.question)
    library_inventory_requested = _library_inventory_request(run.question)
    library_document = (
        _attach_library_paper(session, run, run.question) if library_paper_requested else None
    )

    # documents the user attached to this question (uploaded PDFs / links):
    # they are the primary sources, and they enter the prompt as FULL per-page
    # text (not a flat excerpt) so the answer can point at real passages
    attached = _attached_documents(session, run)

    # the agent's first move: decide what THIS question needs. One routing
    # call reads the intent (any phrasing, any language); the old keyword
    # heuristics remain only as its fallback.
    settings = get_settings()
    run_config = dict(run.config or {})
    web_search_authorized = bool(
        settings.websearch_enabled
        and run_config.get("web_search")
        and run_config.get("web_search_public_data_confirmed")
    )
    workspace_types = tuple(
        action
        for action in workspace_action_types_requested(run.question)
        if not (
            (library_paper_requested or library_inventory_requested) and action == "open_library"
        )
    )
    control_only_request = bool(workspace_types) and all(
        action in CONTROL_WORKSPACE_ACTION_TYPES for action in workspace_types
    )
    plan = (
        _heuristic_plan(
            run.question,
            attached=bool(attached),
            web_available=web_search_authorized,
        )
        if library_paper_requested or library_inventory_requested or control_only_request
        else _plan_ask(
            run.question,
            pool,
            attached_title=attached[0][0].title if attached else None,
            web_available=web_search_authorized,
        )
    )
    if library_paper_requested:
        plan.academic_search = False
        plan.web_search = False
        plan.search_query = ""
        plan.web_query = ""
        plan.show_paper = library_document is not None
        plan.planner = "library"
    elif library_inventory_requested:
        plan.academic_search = False
        plan.web_search = False
        plan.search_query = ""
        plan.web_query = ""
        plan.show_paper = False
        plan.save_paper = False
        plan.planner = "library"
    plan = _align_plan_with_workspace_outcome(
        run.question,
        plan,
        workspace_types=workspace_types,
    )
    if explicit_paper_discovery_request(run.question) and not attached:
        # A routing miss must never turn an explicit paper-discovery request
        # into a web-only definition answer.
        plan.academic_search = True
        if not plan.search_query:
            plan.search_query = _search_query(run.question, pool)
        initial_discovery = paper_discovery_constraints(run.question)
        if initial_discovery.requested_count > 1:
            plan.compare_papers = True
            plan.compare_count = initial_discovery.requested_count
            # A cross-paper comparison is materially easier to inspect as an
            # editable table. The user does not need to know that this view
            # exists or explicitly request the word "table".
            if _COMPARE_WISH.search(run.question):
                plan.table = True
    if web_search_authorized and _OFFICIAL_SOURCE_WISH.search(run.question) and not attached:
        # When the user asks for official sources, a model-routing miss must
        # not silently replace those primary sources with scholarly results.
        # The web query is still formulated separately below, so the raw
        # conversational request never reaches the search provider.
        plan.web_search = True
        if not plan.web_query:
            plan.web_query = _web_search_query(run.question, pool)
    # Defense in depth for runs created by older clients or legacy database
    # rows: a planner can never elevate itself into Sonar. Only the explicit
    # request-bound confirmation stored at creation authorizes web search.
    if not web_search_authorized:
        plan.web_search = False
        plan.web_query = ""
    # The routing model usually supplies both searches. If it omitted one or
    # merely echoed the conversational request, a dedicated query-writer gets
    # the final say. No external provider receives ``run.question`` directly.
    if plan.academic_search and (query_requires_formulation(plan.search_query, run.question)):
        plan.search_query = _search_query(run.question, pool)
    if plan.web_search:
        # The planner may have seen an attached document title while deciding
        # whether web evidence is useful. Sonar must receive a query derived
        # only from the separately confirmed public request, never that draft
        # or any upload context.
        plan.web_query = _web_search_query(run.question, pool)
    if _run_was_cancelled(session, run):
        return
    recorder.emit(
        StageName.RETRIEVAL,
        "ask_planned",
        {
            "phase": "planning",
            "label": (
                "Preparing a precise scholarly search and primary-paper check"
                if plan.academic_search and (plan.show_paper or plan.save_paper)
                else (
                    "Preparing the scholarly and web evidence route"
                    if plan.academic_search and plan.web_search
                    else "Preparing the shortest grounded route to the answer"
                )
            ),
            "planner": plan.planner,
            "academic_search": plan.academic_search,
            "web_search": plan.web_search,
            "chart": plan.chart,
            "chart_kind": plan.chart_kind,
            "cite": plan.cite,
            "show_paper": plan.show_paper,
            "save_paper": plan.save_paper,
            "compare_papers": plan.compare_papers,
            "table": plan.table,
            "compare_count": plan.compare_count,
        },
    )

    # Citation metadata for a private upload is resolved only from a strong
    # public identifier already stored on the work. Automatic title-search
    # egress would disclose private workspace data and is forbidden.
    wants_citation = plan.cite
    web_steps: list[ToolStep] = []
    web_search_budget = WebSearchCallBudget(limit=WEB_SEARCH_MAX)
    citation_verified: bool | None = None
    if wants_citation and attached and not is_verified_work_id(attached[0][0].id):
        merged, upgraded, enrich_steps = _enrich_unverified_work(session, attached[0][0])
        attached[0] = (merged, attached[0][1], attached[0][2], attached[0][3])
        citation_verified = upgraded
        for enrich_step in enrich_steps:
            web_steps.append(enrich_step)
            session.add(
                ChatMessageRow(
                    org_id=run.org_id,
                    run_id=run.id,
                    role="tool",
                    content=enrich_step.summary,
                    payload=enrich_step.model_dump(),
                )
            )
        if _run_was_cancelled(session, run):
            return
        session.commit()  # publish enrichment steps while the answer continues

    # retrieval, as the plan decided it. After a thin first pass the agent
    # reflects once: a refined query from a different angle, visibly logged
    # as a tool step — never a silent retry, never an endless loop.
    works: list[WorkRecord]
    primary = ""
    refined_round = False
    research_steps: list[ToolStep] = []
    iteration_cursor = 0
    discovery = paper_discovery_constraints(run.question)
    explicit_paper_discovery = explicit_paper_discovery_request(run.question)
    constrained_paper_set = bool(
        explicit_paper_discovery
        and not attached
        and (
            discovery.requested_count > 1
            or discovery.minimum_year is not None
            or discovery.primary_only
            or discovery.read_sources
        )
    )
    # The requested output count is not a safe retrieval cap. Three final
    # papers need a broader candidate pool so year, evidence type, duplicates
    # and missing full texts can be checked without silently lowering quality.
    retrieval_limit = min(
        ASK_MAX_SOURCES,
        max(
            plan.source_count,
            discovery.requested_count * 4 if constrained_paper_set else 0,
            12 if constrained_paper_set else 0,
        ),
    )
    if library_inventory_requested:
        library_step, works = _search_library_step(
            session,
            run,
            run.question,
            "the user asked about papers stored in their Library",
        )
        source = "library"
        iteration_cursor += 1
        library_step.iteration = iteration_cursor
        research_steps.append(library_step)
        session.add(
            ChatMessageRow(
                org_id=run.org_id,
                run_id=run.id,
                role="tool",
                content=library_step.summary,
                payload=library_step.model_dump(),
            )
        )
        session.commit()
    elif not plan.academic_search:
        works, source = [], "attached-only" if attached else "not-needed"
    else:
        primary = plan.search_query or _search_query(run.question, pool)
        works, source = _quick_search(run.question, primary, limit=retrieval_limit)
        if _run_was_cancelled(session, run):
            return
        search_step = ToolStep(
            tool="find_papers",
            query=primary,
            reason="the question benefits from academic evidence",
            results=[
                {"id": work.id, "title": work.title, "year": work.year}
                for work in works[:retrieval_limit]
            ],
            iteration=iteration_cursor + 1,
        )
        iteration_cursor += 1
        research_steps.append(search_step)
        session.add(
            ChatMessageRow(
                org_id=run.org_id,
                run_id=run.id,
                role="tool",
                content=search_step.summary,
                payload=search_step.model_dump(),
            )
        )
        session.commit()  # the live timeline sees the first retrieval immediately
        previous_queries = [primary]
        # A research answer is not allowed to mistake one lucky or noisy query
        # for adequate coverage. Academic-only turns inspect at least three
        # independent formulations. Mixed turns reserve one of those minimum
        # three passes for the live web and therefore start with two scholarly
        # angles. After that floor, the model reassesses the accumulated titles
        # and can request further passes up to the global 20-search ceiling.
        academic_minimum = 2 if plan.web_search and settings.websearch_enabled else 3
        academic_search_cap = (
            RESEARCH_SEARCH_MAX - 1
            if plan.web_search and settings.websearch_enabled
            else RESEARCH_SEARCH_MAX
        )
        while len(previous_queries) < academic_search_cap:
            below_minimum = len(previous_queries) < academic_minimum
            if below_minimum and (constrained_paper_set or explicit_paper_discovery):
                refined = _multi_paper_followup_query(run.question, previous_queries, pool)
            elif below_minimum:
                refined = _research_followup_query(
                    run.question,
                    previous_queries,
                    pool,
                    surface="academic",
                )
            elif (
                constrained_paper_set
                and len(paper_discovery_satisfying_works(run.question, works))
                < discovery.requested_count
            ):
                refined = _multi_paper_followup_query(run.question, previous_queries, pool)
            elif explicit_paper_discovery and not paper_discovery_has_clear_match(
                run.question, works
            ):
                refined = paper_discovery_followup_query(run.question, previous_queries)
            else:
                refined = _assess_material(run.question, works, pool) or ""
                if not refined:
                    break
            normalized = " ".join(refined.casefold().split())
            if normalized in {" ".join(query.casefold().split()) for query in previous_queries}:
                refined = _research_followup_query(
                    run.question,
                    previous_queries,
                    pool,
                    surface="academic",
                )
            more, retry_source = _quick_search(
                run.question,
                refined,
                limit=retrieval_limit,
            )
            if _run_was_cancelled(session, run):
                return
            known = {w.id for w in works}
            fresh = [w for w in more if w.id not in known]
            works = works + fresh
            source = source if works and source != "none" else retry_source
            refined_round = True
            retry_step = ToolStep(
                tool="find_papers",
                query=refined,
                reason=(
                    "checking the named paper from a distinct scholarly angle"
                    if explicit_paper_discovery
                    else "the first search looked thin; one refined pass from a different angle"
                ),
                results=[
                    {"id": w.id, "title": w.title, "year": w.year} for w in fresh[:retrieval_limit]
                ],
                iteration=iteration_cursor + 1,
            )
            iteration_cursor += 1
            research_steps.append(retry_step)
            session.add(
                ChatMessageRow(
                    org_id=run.org_id,
                    run_id=run.id,
                    role="tool",
                    content=retry_step.summary,
                    payload=retry_step.model_dump(),
                )
            )
            session.commit()  # publish every distinct pass before synthesis
            previous_queries.append(refined)

        if explicit_paper_discovery and len(works) > 1:
            works, _ = dedup_by_title(works)
            works, _ = merge_same_study(works)
            works = sorted(
                works,
                key=lambda work: paper_discovery_has_clear_match(run.question, [work]),
                reverse=True,
            )
    # Evidence type is a user constraint, not a presentation preference. A
    # request for original or empirical papers must not silently fill a table
    # with reviews merely because they rank highly. Attached documents remain
    # available because the user explicitly supplied them for discussion.
    works, _omitted_secondary = filter_primary_research(run.question, works)
    if constrained_paper_set:
        works = paper_discovery_satisfying_works(run.question, works)
    attached_ids = {record.id for record, *_ in attached}
    works = [record for record, *_ in attached] + [w for w in works if w.id not in attached_ids]
    if plan.compare_papers and not attached and len(works) > 1:
        # A journal publication, repository copy and preprint of one study are
        # one comparison candidate, not three independent pieces of evidence.
        # Canonicalize before ranking so duplicate versions cannot occupy all
        # requested table rows.
        works, _ = dedup_by_title(works)
        works, _ = merge_same_study(works)
        # Refined retrieval is appended to the first pass. Re-rank the merged
        # set once so the final table is chosen by the same relevance, impact
        # and recency signals instead of "first query first, second query
        # later". This also pushes a superficially recent but off-topic top-up
        # below a direct LLM paper.
        comparison_protocol = ReviewProtocol(
            question=primary or run.question,
            query_string=primary,
        )
        works = [ranked.work for ranked in rank_works(works, comparison_protocol, now_year=None)]
    recorder.emit(
        StageName.RETRIEVAL,
        "ask_retrieval_done",
        {
            "phase": "retrieval",
            "label": (
                f"Reviewing {len(works)} retrieved source"
                f"{'s' if len(works) != 1 else ''} and selecting the strongest evidence"
                if works
                else "Checking the available evidence before answering"
            ),
            "sources_found": len(works),
            "source": source,
            "mode": "ask",
            "attached_documents": len(attached),
            "refined_round": refined_round,
        },
    )
    _persist_ask_sources(session, run, works, attached_ids=attached_ids)
    language = _ask_response_language(run)
    budget = AnswerBudget(
        pool,
        system=ASK_SYSTEM + response_language_instruction(language),
        render=_render_sources,
    )
    attached_parts, attached_pages = _attached_parts(attached)
    budget.plan(
        [*attached_parts, "", f"Question: {run.question}"],
        works,
        len(attached_parts) if works else None,
    )

    # Compound requests are fulfilled in dependency order: collect papers,
    # structure the comparison, then attempt optional
    # PDF/Library actions. A missing OA copy must never erase the comparison
    # that abstracts and verified metadata can still support.
    # Comparison relevance is harder than ordinary top-k retrieval. Inspect a
    # broad enough tail for distinct requested entities (extensions, models,
    # methods, etc.) instead of filling a five-row table with five editions of
    # the first highly cited work.
    candidate_buffer = max(12, plan.compare_count * 3)
    comparison_candidates = (
        works[
            : min(
                len(works),
                plan.compare_count + candidate_buffer,
                ASK_MAX_SOURCES,
            )
        ]
        if plan.compare_papers
        else []
    )
    comparison_works = comparison_candidates[: plan.compare_count]
    comparison_evidence = {record.id: record.abstract or "" for record in comparison_candidates}
    read_outcomes: list[ToolStep] = []
    read_pages_by_id: dict[str, tuple[int, list[str]]] = {}
    if discovery.read_sources and comparison_candidates:
        read_targets = comparison_candidates[: discovery.requested_count]
        for target_index, record in enumerate(read_targets, start=1):
            if _run_was_cancelled(session, run):
                return
            read_result: tuple[ToolStep, list[str] | None] | None = None
            adds = len(_read_block(record, "")) + _READ_EVIDENCE_CHARS
            if not read_pages_by_id:
                adds += len(_READ_SOURCES_HEADER)
            with budget.optional("read_sources", adds=adds) as allowed:
                if allowed:
                    recorder.emit(
                        StageName.RETRIEVAL,
                        "ask_source_reading",
                        {
                            "phase": "reading",
                            "label": (
                                f"Reading primary source {target_index} of "
                                f"{len(read_targets)}: {record.title[:72]}"
                            ),
                            "work_id": record.id,
                        },
                    )
                    read_result = _read_paper_step(
                        session,
                        run,
                        record.id,
                        "the user asked to read the primary sources before comparing them",
                    )
            if read_result is None:
                if read_outcomes:
                    budget.skip("read_sources", partial=True)
                break
            read_step, read_pages = read_result
            iteration_cursor += 1
            read_step.iteration = iteration_cursor
            read_outcomes.append(read_step)
            research_steps.append(read_step)
            session.add(
                ChatMessageRow(
                    org_id=run.org_id,
                    run_id=run.id,
                    role="tool",
                    content=read_step.summary,
                    payload=read_step.model_dump(),
                )
            )
            if read_pages:
                document_id = int(read_step.results[0]["document_id"])
                read_pages_by_id[record.id] = (document_id, read_pages)
                comparison_evidence[record.id] = _focused_full_text_evidence(
                    read_pages,
                    run.question,
                    budget=_READ_EVIDENCE_CHARS,
                )
                if _READ_SOURCES_HEADER not in budget.added:
                    budget.added.append(_READ_SOURCES_HEADER)
                budget.added.append(_read_block(record, comparison_evidence[record.id]))
            session.commit()

    comparison_table: dict[str, Any] | None = None
    if plan.table and len(comparison_candidates) >= 2:
        columns = plan.table_columns or [
            "study design",
            "dataset or sample",
            "human baseline",
            "key result",
            "limitations",
        ]
        rows = max(2, min(50, plan.compare_count))
        adds = len(_table_part({}, len(works), plan.compare_count)) + table_output_chars(
            columns, rows
        )
        table_works, table_cost = _table_candidates(
            budget,
            comparison_candidates,
            columns,
            comparison_evidence,
            objective=run.question,
            minimum=rows,
            adds=adds,
        )
        if not table_works:
            budget.skip("table")
        else:
            with budget.optional("table", cost=table_cost, adds=adds) as allowed:
                if allowed:
                    comparison_table = _extract_data_table(
                        pool,
                        table_works,
                        columns,
                        comparison_evidence,
                        objective=run.question,
                        max_rows=plan.compare_count,
                        propagate_budget=True,
                    )
        if comparison_table is not None:
            budget.added.append(_table_part(comparison_table, len(works), plan.compare_count))
            included_ids = [
                _normalize_work_id(match.group(0))
                for row in comparison_table["rows"]
                if row
                for match in [_ID_PATTERN.search(str(row[0]))]
                if match is not None
            ]
            by_comparison_id = {record.id: record for record in comparison_candidates}
            comparison_works = [
                by_comparison_id[work_id] for work_id in included_ids if work_id in by_comparison_id
            ]
            table_step = ToolStep(
                tool="extract_data",
                query=", ".join(columns),
                reason="the user asked for a structured cross-paper comparison",
                results=[comparison_table],
                iteration=iteration_cursor + 1,
            )
            iteration_cursor += 1
            research_steps.append(table_step)
            table_rows = [[str(cell) for cell in row] for row in comparison_table["rows"]]
            resource = data_table(
                "Evidence comparison",
                [str(column) for column in comparison_table["columns"]],
                table_rows,
                run.id,
                numbering={
                    record.id: index + 1 for index, record in enumerate(comparison_candidates)
                },
            )
            session.add(
                ChatMessageRow(
                    org_id=run.org_id,
                    run_id=run.id,
                    role="tool",
                    content=table_step.summary,
                    payload={
                        **table_step.model_dump(),
                        "table_kind": "evidence_comparison",
                        "table": {
                            "title": "Evidence comparison",
                            "columns": [str(column) for column in comparison_table["columns"]],
                            "rows": table_rows,
                        },
                        **resource.payload(),
                    },
                )
            )
    elif comparison_works:
        compare_step = ToolStep(
            tool="compare_papers",
            query=run.question,
            reason="the user asked for a cross-paper overview",
            results=[
                {
                    "id": record.id,
                    "title": record.title,
                    "year": record.year,
                    "venue": record.venue,
                    "doi": record.doi,
                    "cited_by_count": record.cited_by_count,
                    "authors": record.authors[:6],
                    "abstract": (record.abstract or "")[:2400],
                    "url": source_record_url(record),
                }
                for record in comparison_works
            ],
            iteration=iteration_cursor + 1,
        )
        iteration_cursor += 1
        research_steps.append(compare_step)
        session.add(
            ChatMessageRow(
                org_id=run.org_id,
                run_id=run.id,
                role="tool",
                content=compare_step.summary,
                payload=compare_step.model_dump(),
            )
        )
    if comparison_works:
        if _run_was_cancelled(session, run):
            return
        session.commit()

    # The web phase is a bounded agent loop, not a single blind search. The
    # plan call is the first decision; after each observation the model may
    # search from another angle, open an exact result URL, or stop. Academic
    # retrieval above counts toward the same adaptive tool budget.
    direct_urls = list(
        dict.fromkeys(
            match.group(0).rstrip(".,);]") for match in _URL_IN_QUESTION.finditer(run.question)
        )
    )[:2]
    direct_url = direct_urls[0] if direct_urls else ""
    url_reader_target = _work_from_shared_url(direct_url) if direct_url else None
    if url_reader_target and url_reader_target.id not in {work.id for work in works}:
        works.insert(0, url_reader_target)
        if session.get(WorkRow, url_reader_target.id) is None:
            session.add(
                WorkRow(
                    id=url_reader_target.id,
                    doi=url_reader_target.doi,
                    title=url_reader_target.title,
                    year=url_reader_target.year,
                    payload=url_reader_target.model_dump(mode="json"),
                )
            )
            session.flush()
        existing_source = session.scalar(
            select(SourceRecordRow.id).where(
                SourceRecordRow.run_id == run.id,
                SourceRecordRow.work_id == url_reader_target.id,
            )
        )
        if existing_source is None:
            session.add(
                SourceRecordRow(
                    org_id=run.org_id,
                    run_id=run.id,
                    work_id=url_reader_target.id,
                    source="shared-url-ask",
                    corpus_version=None,
                )
            )
            session.flush()
    discovered_reader_target = (
        attached[0][0]
        if attached
        else (
            url_reader_target
            or (
                comparison_works[0]
                if comparison_works and plan.compare_papers
                else _reader_target(run.question, works)
            )
        )
    )
    has_local_reader_source = bool(
        discovered_reader_target
        and any(record.id == discovered_reader_target.id for record, *_ in attached)
    )
    has_primary_paper_action = bool(
        discovered_reader_target
        and (plan.show_paper or plan.save_paper)
        and (
            has_local_reader_source
            or discovered_reader_target.pdf_url
            or discovered_reader_target.arxiv_id
            or discovered_reader_target.pmcid
            or discovered_reader_target.oa_url
            or discovered_reader_target.oa_locations
        )
    )
    should_use_web_agent = bool(direct_url) or (
        web_search_authorized
        and (
            plan.web_search
            or bool(
                discovered_reader_target
                and (plan.show_paper or plan.save_paper)
                and not has_primary_paper_action
            )
        )
        and settings.websearch_enabled
    )
    explicit_web_research = not direct_urls and bool(
        plan.web_search or _EXPLICIT_WEB_WISH.search(run.question)
    )
    base_tool_calls, hard_tool_limit = _research_tool_call_limits(
        run.question,
        explicit_paper_discovery=explicit_paper_discovery,
        explicit_web_research=explicit_web_research,
        substantive_research_refinement=bool(plan.academic_search or plan.web_search),
    )
    if should_use_web_agent and iteration_cursor < hard_tool_limit:
        offered = _available_tools(has_works=bool(works), has_documents=bool(attached))
        web_tools: dict[str, str] = {
            name: offered[name] for name in ("web_search", "read_webpage") if name in offered
        }
        if not web_search_authorized:
            # A shared exact URL authorizes only that allow-listed read. It is
            # not consent for a broader Sonar query chosen by the model.
            web_tools.pop("web_search", None)
        before_agent_steps = len(research_steps)
        agent_discovered: list[WorkRecord] = []
        with budget.optional("web") as allowed:
            if allowed:
                initial_decision = (
                    {
                        "action": "tool",
                        "tool": "read_webpage",
                        "url": direct_url,
                        "reason": "the user shared this page and its contents matter",
                    }
                    if direct_url
                    else {
                        "action": "tool",
                        "tool": "web_search",
                        "query": plan.web_query or _web_search_query(run.question, pool),
                        "reason": "the question benefits from current web sources",
                    }
                )
                _run_quick_answer_research_agent(
                    session,
                    run,
                    pool,
                    request=run.question,
                    history="",
                    works=works,
                    discovered_works=agent_discovered,
                    steps=research_steps,
                    tools=web_tools,
                    base_tool_calls=base_tool_calls,
                    hard_tool_limit=hard_tool_limit,
                    minimum_searches=(RESEARCH_SEARCH_MIN if not direct_url else 0),
                    preferred_search_tool="web_search",
                    source="agent-research-ask",
                    initial_decision=initial_decision,
                    plan_steps=(
                        "Inspect the requested live or shared web evidence",
                        "Open the strongest source when its full content matters",
                        "Check evidence coverage before writing the answer",
                    ),
                    web_search_budget=web_search_budget,
                    trusted_read_urls=direct_urls,
                )
        if _run_was_cancelled(session, run):
            return
        agent_steps = research_steps[before_agent_steps:]
        refused = [
            step
            for step in agent_steps
            if step.results and step.results[0].get("error_code") == "budget_exceeded"
        ]
        if refused or "web" in budget.skipped:
            budget.skip("web", partial=len(refused) < len(agent_steps))
        agent_web_steps = [
            step for step in agent_steps if step.tool in {"web_search", "read_webpage"}
        ]
        web_steps.extend(agent_web_steps)
        budget.added.extend(_web_parts(agent_web_steps))
        if discovered_reader_target is not None:
            for step in web_steps:
                repaired = _arxiv_discovery_from_tool_step(
                    session,
                    discovered_reader_target.id,
                    step,
                )
                if repaired is not None:
                    agent_discovered = [work for work in agent_discovered if work.id != repaired.id]
                    agent_discovered.append(repaired)
                    _attach_discovered_works(
                        session,
                        run,
                        [repaired],
                        source=f"{step.tool}-ask",
                    )
        if agent_discovered:
            found_by_id = {work.id: work for work in agent_discovered}
            works = list(found_by_id.values()) + [
                work for work in works if work.id not in found_by_id
            ]
            discovered_reader_target = _reader_target(run.question, works)
        iteration_cursor = max(iteration_cursor, len(research_steps))

    if discovered_reader_target is None and works:
        discovered_reader_target = _reader_target(run.question, works)

    # Open either the attached paper or the most relevant paper discovered by
    # the quick search. This is deliberately after the bounded search loop:
    # the reader acts on real metadata and a legal OA location, never on a
    # model-invented URL. The same path downloads arXiv/repository PDFs and
    # produces server-verified highlights for the normal split reader.
    reader_outcome: dict[str, object] | None = None
    reader_error: str | None = None
    reader_target = discovered_reader_target
    if plan.show_paper and reader_target is not None:
        explicit_reader_request = bool(
            _SHOW_PAPER_ASK.search(run.question) or library_paper_requested
        )
        reader_reason = (
            "the user asked to see the relevant passages in the paper"
            if explicit_reader_request
            else "this primary paper materially improves the explanation"
        )
        reader_result: tuple[ToolStep, dict[str, Any] | None] | None = None
        reader_cost, reader_tokens = annotation_cost(pool, run.question)
        reader_adds = len(_reader_part({}, reader_target.id)) + (
            reader_tokens * CHARS_PER_OUTPUT_TOKEN
        )
        with budget.optional(
            "reader",
            cost=reader_cost,
            adds=reader_adds,
            priority=explicit_reader_request,
        ) as allowed:
            if allowed:
                recorder.emit(
                    StageName.RETRIEVAL,
                    "ask_reader_started",
                    {
                        "phase": "reading",
                        "label": (
                            "Opening the requested paper and locating its strongest passages"
                            if explicit_reader_request
                            else "Opening the primary paper to ground the explanation"
                        ),
                        "work_id": reader_target.id,
                    },
                )
                reader_result = _show_paper_step(
                    session,
                    run,
                    pool,
                    reader_target.id,
                    run.question,
                    reader_reason,
                )
        if _run_was_cancelled(session, run):
            return
        if reader_result is not None:
            reader_step, reader_panel = reader_result
            research_steps.append(reader_step)
            reader_payload: dict[str, object] = reader_step.model_dump()
            if reader_panel is not None:
                reader_outcome = reader_step.results[0] if reader_step.results else None
                reader_payload.update(reader_panel)
                if reader_outcome is not None:
                    budget.added.append(_reader_part(reader_outcome, reader_target.id))
            elif reader_step.results:
                reader_error = str(reader_step.results[0].get("error") or "") or None
            session.add(
                ChatMessageRow(
                    org_id=run.org_id,
                    run_id=run.id,
                    role="tool",
                    content=reader_step.summary,
                    payload=reader_payload,
                )
            )
            session.commit()  # publish/open the reader step before the final answer

    library_outcome: dict[str, object] | None = None
    library_error: str | None = None
    if plan.save_paper and reader_target is not None:
        recorder.emit(
            StageName.RETRIEVAL,
            "ask_library_started",
            {
                "phase": "library",
                "label": "Saving the verified paper and its source record to the Library",
                "work_id": reader_target.id,
            },
        )
        save_step, save_payload = _save_paper_step(
            session,
            run,
            reader_target.id,
            "the user asked to keep this paper in the Library",
        )
        if _run_was_cancelled(session, run):
            return
        research_steps.append(save_step)
        payload: dict[str, object] = save_step.model_dump()
        if save_payload is not None:
            payload.update(save_payload)
            library_outcome = save_step.results[0] if save_step.results else None
        elif save_step.results:
            library_error = str(save_step.results[0].get("error") or "") or None
        session.add(
            ChatMessageRow(
                org_id=run.org_id,
                run_id=run.id,
                role="tool",
                content=save_step.summary,
                payload=payload,
            )
        )
        session.commit()

    # Outcome-level requests also work on the very first Quick Answer turn.
    # The user never has to know that Visual Lab, Surveys or another native
    # destination exists before asking for the result. The proposal is
    # complete and editable, while execution still requires confirmation.
    workspace_actions: list[dict[str, Any]] = []
    if workspace_types:
        workspace_context_parts = [f"[{record.id}] {record.title}" for record in works[:10]]
        if comparison_table is not None:
            workspace_context_parts.append(
                "Structured overview: " + json.dumps(comparison_table, ensure_ascii=False)[:6_000]
            )
        workspace_context = "\n".join(workspace_context_parts)
        proposal_cost = workspace_proposal_cost(pool, run.question, context=workspace_context)
        proposals: list[dict[str, Any]] | None = None
        if proposal_cost:
            with budget.optional(
                "workspace", cost=proposal_cost, adds=len(_WORKSPACE_PART)
            ) as allowed:
                proposals = propose_workspace_actions(
                    pool,
                    run.question,
                    context=workspace_context,
                    allow_model=allowed,
                    propagate_budget=True,
                )
        if proposals is None:
            proposals = propose_workspace_actions(
                pool, run.question, context=workspace_context, allow_model=False
            )
        if _run_was_cancelled(session, run):
            return
        workspace_actions = bind_workspace_actions(
            proposals,
            project_id=run.project_id,
            source_type="research_chat",
            source_id=run.public_id,
            source_title=run.title or run.question,
            source_numeric_id=run.id,
            request=run.question,
            evidence_context="\n".join(workspace_context_parts),
        )
        if workspace_actions:
            workspace_step = ToolStep(
                tool="workspace_action",
                query=str(
                    workspace_actions[0].get("title") or workspace_actions[0].get("type") or ""
                ),
                reason="the requested outcome is ready as an editable native workspace",
                results=workspace_actions,
                iteration=iteration_cursor + 1,
            )
            iteration_cursor += 1
            research_steps.append(workspace_step)
            session.add(
                ChatMessageRow(
                    org_id=run.org_id,
                    run_id=run.id,
                    role="tool",
                    content=workspace_step.summary,
                    payload={
                        **workspace_step.model_dump(),
                        "kind": "workspace_action",
                        "workspace_actions": workspace_actions,
                    },
                )
            )
            if _run_was_cancelled(session, run):
                return
            session.commit()

    # an explicit chart wish is honoured right in the quick answer
    chart = None
    chart_summary: dict[str, object] = {}
    if plan.chart and plan.chart_kind and works:
        if _run_was_cancelled(session, run):
            return
        chart, chart_summary = build_chart(plan.chart_kind, session, run)

    prompt_parts = list(attached_parts)
    reader_evidence_docs: dict[str, tuple[int, list[str]]] = {
        **read_pages_by_id,
        **attached_pages,
    }
    sources_slot: int | None = None
    web_findings = _render_web_findings(web_steps)
    page_reads = [
        step.results[0]
        for step in web_steps
        if step.tool == "read_webpage" and step.results and step.results[0].get("excerpt")
    ]
    web_source_count = sum(len(step.results) for step in web_steps)
    has_web_evidence = bool(web_findings or page_reads)
    if works:
        if library_inventory_requested:
            prompt_parts.append(
                "The papers below are exact matches from the user's private "
                "workspace Library. Answer the inventory question directly, "
                "name the matching titles and never say you lack Library "
                "access. Do not imply that a public scholarly or web search "
                "found them."
            )
        sources_slot = len(prompt_parts)
        prompt_parts.append("")
    elif has_web_evidence:
        prompt_parts.append(
            "No matching academic paper was retrieved, but useful live web "
            "evidence is provided below. Answer the user's question directly "
            "from that evidence and cite every supported claim by its exact [web:...] key. "
            "You may mention the missing academic match briefly as a caveat, "
            "but NEVER respond with only a no-sources message, a request to "
            "rephrase, or a suggestion to search again."
        )
    elif workspace_actions:
        prompt_parts.append(
            "No source retrieval was needed for this outcome: the editable "
            "workspace preview was prepared from the user's own brief. Do not "
            "apologize for missing sources, ask them to rephrase, or recommend "
            "a literature search. Confirm what is ready and how the user can "
            "continue after the explicit confirmation."
        )
    elif library_inventory_requested:
        prompt_parts.append(
            "The user's private workspace Library was searched directly and "
            "no stored paper matched this topic. Say that plainly. Never say "
            "you lack Library access, and do not substitute public results."
        )
    elif library_paper_requested:
        prompt_parts.append(
            "The user asked to open a paper already stored in their Library, "
            "but no stored PDF was available. Say this directly and suggest "
            "adding a paper to the Library. Do not search the public scholarly "
            "index and do not claim that a reader is open."
        )
    else:
        prompt_parts.append(
            "No academic or web source could be retrieved for this question. "
            "Say so honestly and suggest how to rephrase or that a full search "
            "may help."
        )
    prompt_parts.extend(_web_parts(web_steps))
    if read_outcomes:
        readable_ids = {
            str(step.results[0].get("id") or "")
            for step in read_outcomes
            if step.status == "completed" and step.results
        }
        failed_reads = [
            step.results[0] for step in read_outcomes if step.status == "failed" and step.results
        ]
        if readable_ids:
            prompt_parts.append(
                f"{_READ_SOURCES_HEADER}\n\n"
                + "\n\n".join(
                    _read_block(record, comparison_evidence[record.id])
                    for record in comparison_candidates
                    if record.id in readable_ids and comparison_evidence.get(record.id)
                )
            )
        if failed_reads:
            prompt_parts.append(
                "Full-text retrieval was attempted but unavailable for: "
                + "; ".join(
                    f"[{item.get('id')}] {item.get('title')}: {item.get('error')}"
                    for item in failed_reads
                )
                + ". Keep those papers visible when their metadata is relevant, but state that "
                "their complete text was not available and do not attribute unreported values."
            )
    if comparison_table is not None:
        prompt_parts.append(_table_part(comparison_table, len(works), plan.compare_count))
    elif "table" in budget.skipped:
        prompt_parts.append(
            "The requested comparison table was not built because it did not fit "
            "this question's AI capacity; a sentence below your answer already "
            "says so. Give the useful source-grounded overview in prose, do not "
            "mention the missing table, do not invent cells and do not claim a "
            "table is visible."
        )
    elif plan.table:
        prompt_parts.append(
            "The requested comparison table was not shown because the "
            "retrieved material could not ground any of its substantive "
            "comparison fields. Explain the missing evidence briefly and give "
            "the useful source-grounded overview in prose; do not invent cells "
            "or claim a table is visible."
        )
    if workspace_actions:
        prompt_parts.append(_WORKSPACE_PART)
    if plan.chart:
        prompt_parts.append(
            "The user asked for a chart. "
            + (
                "The requested analytical chart is attached below your answer; "
                "refer to its actual dimension and values briefly."
                if chart
                else (
                    "It was not rendered because it would not be meaningful "
                    "from the available values. State the exact limitation "
                    "briefly and do not claim a chart is visible. Reason: "
                    + str(
                        (chart_summary or {}).get("reason")
                        or "the requested dimension is not sufficiently populated"
                    )
                )
            )
        )
    if wants_citation:
        cite_fact = (
            "A ready-to-copy citation card (BibTeX, RIS, APA tabs with a "
            "copy button) appears DIRECTLY BELOW this answer in the chat, titled Ready to cite. "
            "Refer to it exactly as the citation card below this answer — do "
            "not invent buttons, menus or file locations, and never print "
            "BibTeX, RIS or any code block yourself. Describe it naturally "
            "in the response language; never copy this instruction or the "
            "phrase 'A ready-to-copy citation card appears' into the answer."
        )
        if citation_verified is True:
            cite_fact += (
                " The upload's metadata WAS confirmed through its stored public "
                "identifier; mention briefly what was confirmed."
            )
        elif citation_verified is False:
            cite_fact += (
                " The upload's stored public identifier could NOT be confirmed "
                "against the available scholarly source: say so plainly, note that the card is "
                "built from the file itself, and make no publication claims "
                "beyond the material."
            )
        prompt_parts.append(cite_fact)
    if reader_outcome is not None:
        prompt_parts.append(_reader_part(reader_outcome, reader_target.id if reader_target else ""))
    elif "reader" in budget.skipped:
        prompt_parts.append(
            "The most relevant paper was identified, but opening it did not fit "
            "this question's AI capacity; a sentence below your answer already "
            "says so. Do not mention it again and do not claim that the reader "
            "or highlights are visible."
        )
    elif reader_error:
        prompt_parts.append(
            "The most relevant paper was identified, but its full text could "
            "not be opened legally: "
            + reader_error
            + ". Say this once, briefly and plainly; do not claim that the "
            "reader or highlights are visible."
        )
    if library_outcome is not None:
        prompt_parts.append(
            "The paper is now saved in the user's Library. Confirm this "
            "briefly and do not tell them to upload or save it again."
        )
    elif library_error:
        prompt_parts.append(
            "The paper could not be saved to the Library: "
            + library_error
            + ". Say this briefly and plainly."
        )
    if attached:
        prompt_parts.append(
            "The question is about the attached paper. Skip rule (4): do not "
            "close with the systematic-search reminder, it does not apply here."
        )
    if "read_sources" in budget.skipped or "read_sources" in budget.stopped:
        prompt_parts.append(
            "Not every requested full text was read, because reading more did not "
            "fit this question's AI capacity; a sentence below your answer already "
            "says so. Never attribute full-text values to a paper that was not read."
        )
    if "web" in budget.skipped or "web" in budget.stopped:
        prompt_parts.append(
            "The web research did not run to completion because it did not fit this "
            "question's AI capacity; a sentence below your answer already says so. "
            "Use only the web findings shown."
        )
    prompt_parts.append(f"Question: {run.question}")
    if reader_evidence_docs:
        prompt_parts.append(_EVIDENCE_INSTRUCTION.strip())
    answer_works: list[WorkRecord] = []
    # Ask mode is one synchronous background job rather than the checkpointed
    # review pipeline. Honour an immediate API cancellation before spending on
    # synthesis (and before a restarted worker can overwrite `cancelled`).
    session.refresh(run)
    if run.status == RunStatus.CANCELLED:
        return
    if control_only_workspace_actions(workspace_actions):
        response_reasoning: str | None = None
        response_text = workspace_action_confirmation_text(
            workspace_actions,
            language=_ask_response_language(run),
        )
    else:
        reasoning = resolve_chat_model(
            (run.config or {}).get("model"), allow_locked=True
        ).reasoning_visible
        answered = _answer_within_budget(
            budget,
            recorder,
            prompt_parts,
            works,
            sources_slot,
            web_sources=web_source_count,
            reasoning=reasoning,
        )
        if answered is None:
            mark_failed(run, capacity_message(language))
            return
        response, answer_works = answered
        response_text = response.text
        response_reasoning = response.reasoning
        session.refresh(run)
        if run.status == RunStatus.CANCELLED:
            return
    # evidence is split off the RAW text so its quotes stay verbatim
    body, evidence = _split_evidence(response_text, reader_evidence_docs)
    answer_text = strip_dashes(_tidy_citations(body))
    if wants_citation:  # the card is the single source of citation truth
        answer_text = _strip_selfmade_citations(answer_text)
    by_id = {w.id for w in works}
    cited = [
        work_id
        for work_id in dict.fromkeys(
            _normalize_work_id(value) for value in _ID_PATTERN.findall(answer_text)
        )
        if work_id in by_id
    ]
    sources_considered = len(answer_works)
    answer_payload: dict[str, object] = {
        "kind": "ask_answer",
        "sources_considered": sources_considered,
        "sources_retrieved": len(works),
        "web_sources_considered": web_source_count,
    }
    if evidence:
        answer_payload["evidence"] = evidence
    if response_reasoning:
        answer_payload["reasoning"] = response_reasoning[:40_000]
    evidence_by_id = _evidence_texts(session, run.id, works)
    evidence_by_id.update(_web_evidence_texts(web_steps))
    if evidence_by_id:
        recorder.emit(
            StageName.REPORT,
            "ask_answer_verifying",
            {"label": "Checking cited claims against the retrieved evidence"},
        )
        try:
            report = verify_answer(answer_text, evidence_by_id, LLMEntailmentChecker(pool))
            verdicts = [verdict for verdict in report.verdicts if verdict.reason != OVER_CAPACITY]
            if len(verdicts) < len(report.verdicts):
                budget.skip("claim_check")
                answer_payload["verification"] = {"status": "incomplete", "reason": "capacity"}
            if verdicts:
                answer_payload["claims"] = {
                    "checked": len(verdicts),
                    "flagged": [
                        {"claim": verdict.claim, "support": verdict.support.value}
                        for verdict in verdicts
                        if verdict.support.value != "supported"
                    ],
                }
        except Exception:  # noqa: BLE001 - optional verification must not erase the answer
            logging.exception("quick answer claim verification failed", extra={"run_id": run.id})
            answer_payload["verification"] = {"status": "unavailable"}
    if notice := budget.notice(language):
        answer_text = f"{answer_text}\n\n{notice}"
        answer_payload["skipped"] = list(budget.skipped)
        answer_payload["stopped_early"] = list(budget.stopped)
    _lock_ask_for_finalization(session, run)
    session.add(
        ChatMessageRow(
            org_id=run.org_id,
            run_id=run.id,
            role="assistant",
            content=answer_text,
            citations=cited,
            payload=answer_payload,
        )
    )
    session.flush()
    if chart is not None:
        chart_step = ToolStep(
            tool="show_chart",
            query=plan.chart_kind or "",
            reason="the user asked for a chart",
            results=[chart_summary],
        )
        session.add(
            ChatMessageRow(
                org_id=run.org_id,
                run_id=run.id,
                role="tool",
                content=chart_step.summary,
                payload={**chart_step.model_dump(), **chart.payload()},
            )
        )
    # a citation card closes the answer ONLY when the user asked for a source
    # or citation — never as an unrequested extra
    cite_target = ""
    if wants_citation:
        if attached:
            cite_target = attached[0][0].id
        elif cited or works:
            cite_target = cited[0] if cited else works[0].id
    if cite_target:
        cite = _cite_step(session, run, works, cite_target, "a ready citation for the source")
        if cite is not None:
            cite_step, card_payload = cite
            session.add(
                ChatMessageRow(
                    org_id=run.org_id,
                    run_id=run.id,
                    role="tool",
                    content=cite_step.summary,
                    payload={**cite_step.model_dump(), **card_payload},
                )
            )
    org = session.get(Org, run.org_id)
    if org is not None:
        # The concrete id was authorized before this durable run was queued.
        chat_model = resolve_chat_model((run.config or {}).get("model"), allow_locked=True)
        charge_credits(
            session,
            org,
            action="agent_tools",
            credits=(
                agent_tool_cost(
                    [step.tool for step in research_steps],
                    chat_model.multiplier,
                    plan=plan_for_org(org),
                )
                + question_settlement_cost(
                    chat_model.multiplier,
                    plan=plan_for_org(org),
                    input_chars=len(run.question),
                    sources_considered=sources_considered,
                    output_chars=len(answer_text),
                )
            ),
            run_id=run.id,
            model=chat_model.id,
        )
    set_status(run, RunStatus.COMPLETED)
    run.finished_at = datetime.now(UTC)
    recorder.emit(
        StageName.REPORT,
        "run_completed",
        {
            "mode": "ask",
            "sources_considered": sources_considered,
            "sources_retrieved": len(works),
            "citations": len(cited),
            "web_findings": sum(len(s.results) for s in web_steps),
            "chart": bool(chart),
            "workspace_actions": len(workspace_actions),
            "skipped": list(budget.skipped),
            "stopped_early": list(budget.stopped),
        },
    )
    session.flush()
