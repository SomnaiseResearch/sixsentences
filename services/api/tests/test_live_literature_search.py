"""Review runs without a corpus snapshot search OpenAlex live and report its limits."""

from datetime import date
from typing import Any

import pytest
from api_seams import api_attr, patch_api

from sixsentences_server.api.review.helpers import (
    _LITERATURE_SEARCH_NEEDS_KEY_MESSAGE,
    _LITERATURE_SEARCH_UNAVAILABLE_MESSAGE,
)
from sixsentences_server.api.review.runs import _public_run_error
from sixsentences_server.config import Settings, get_settings
from sixsentences_server.connectors.openalex import OpenAlexError
from sixsentences_server.core.db import Org, Run, db_session, get_default_org, init_db
from sixsentences_server.core.db import Project as ProjectRow
from sixsentences_server.core.models import WorkRecord
from sixsentences_server.corpus.live_openalex import LiveOpenAlexCorpus
from sixsentences_server.llm.mock import mock_pool
from sixsentences_server.pipeline.run import execute_run

WORKS = [
    WorkRecord(id="W11", title="Transformer attention in clinical notes", year=2022),
    WorkRecord(id="W12", title="Transformer screening of abstracts", year=2021),
    WorkRecord(id="W13", title="Survey of attention models", year=2020),
]


class ScriptedOpenAlex:
    """Answers searches from a list, and fails from a given call on."""

    def __init__(self, *, fail_from_call: int | None = None) -> None:
        self.calls = 0
        self.fail_from_call = fail_from_call

    def search(self, query_string: str, *, limit: int = 200, **_: Any) -> list[WorkRecord]:
        del query_string
        self.calls += 1
        if self.fail_from_call is not None and self.calls >= self.fail_from_call:
            raise OpenAlexError("synthetic outage")
        return WORKS[:limit]


def _live_corpus(client: ScriptedOpenAlex, *, search_limit: int = 5_000) -> LiveOpenAlexCorpus:
    return LiveOpenAlexCorpus(
        client,  # type: ignore[arg-type]
        today=date(2026, 12, 5),
        search_limit=search_limit,
    )


def _make_run(session, question: str) -> Run:  # type: ignore[no-untyped-def]
    org = get_default_org(session)
    project = ProjectRow(org_id=org.id, name="live search")
    session.add(project)
    session.flush()
    run = Run(org_id=org.id, project_id=project.id, question=question, status="pending")
    session.add(run)
    session.flush()
    return run


def test_a_run_records_the_live_index_and_marks_capped_searches(settings: Settings) -> None:
    del settings
    init_db()
    corpus = _live_corpus(ScriptedOpenAlex(), search_limit=2)
    with db_session() as session:
        run = _make_run(session, "transformer attention")
        result = execute_run(session, run, corpus=corpus, query_override="transformer")

        assert run.corpus_version == "openalex-live-2026-12-05"
        execution = result.search_executions[0]
        assert execution.platform == "openalex-live-2026-12-05"
        assert execution.limits[0] == "result cap 2 (cap reached, results truncated)"
        assert execution.records_returned == 2
        codes = {warning["code"] for warning in result.quality_warnings}
        assert "corpus_results_capped" in codes


def test_an_uncapped_live_search_adds_no_cap_warning(settings: Settings) -> None:
    del settings
    init_db()
    corpus = _live_corpus(ScriptedOpenAlex())
    with db_session() as session:
        run = _make_run(session, "transformer attention")
        result = execute_run(session, run, corpus=corpus, query_override="transformer")

        assert result.search_executions[0].limits[0] == "result cap 5000"
        codes = {warning["code"] for warning in result.quality_warnings}
        assert "corpus_results_capped" not in codes


def test_expansion_ends_with_a_warning_when_the_live_index_stops_answering(
    settings: Settings,
) -> None:
    del settings
    init_db()

    def handler(model: str, prompt: str) -> str:
        del model
        if "Existing queries" in prompt:
            return '{"queries": ["survey OR screening"]}'
        return (
            '{"inclusion_criteria": ["x"], "exclusion_criteria": [], "query_string": "transformer"}'
        )

    corpus = _live_corpus(ScriptedOpenAlex(fail_from_call=2))
    with db_session() as session:
        run = _make_run(session, "attention models")
        result = execute_run(session, run, corpus=corpus, pool=mock_pool(handler), exhaustive=True)

        assert run.status == "completed"
        assert len(result.search_executions) == 1
        codes = {warning["code"] for warning in result.quality_warnings}
        assert "corpus_expansion_interrupted" in codes


@pytest.mark.parametrize(
    ("api_key", "expected"),
    [
        ("", _LITERATURE_SEARCH_NEEDS_KEY_MESSAGE),
        ("synthetic-openalex-key", _LITERATURE_SEARCH_UNAVAILABLE_MESSAGE),
    ],
)
def test_a_failed_live_search_says_whether_the_key_is_missing(
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    api_key: str,
    expected: str,
) -> None:
    del settings
    monkeypatch.setenv("SIX_OPENALEX_API_KEY", api_key)
    get_settings.cache_clear()
    init_db()
    with db_session() as session:
        org = Org(name="Live search failure")
        session.add(org)
        session.flush()
        run = Run(org_id=org.id, question="synthetic live search", status="pending")
        session.add(run)
        session.flush()
        run_id = run.id

    def unavailable(*args: object, **kwargs: object) -> None:
        del args, kwargs
        raise OpenAlexError("synthetic outage")

    patch_api(monkeypatch, "execute_run", unavailable)
    api_attr("_execute")(
        run_id,
        query="transformer",
        live=False,
        pubmed=False,
        screen=False,
        paper_limit=0,
        screen_limit=0,
        exhaustive=True,
    )

    with db_session() as session:
        failed = session.get(Run, run_id)
        assert failed is not None
        assert failed.status == "failed"
        assert failed.error == expected
    assert _public_run_error(expected) == expected
    get_settings.cache_clear()
