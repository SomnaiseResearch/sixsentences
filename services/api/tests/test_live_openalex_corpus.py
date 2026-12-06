"""The live OpenAlex corpus answers the CorpusStore questions without a snapshot."""

from collections.abc import Iterator
from datetime import date
from typing import Any

import pytest

from sixsentences_server.config import Settings
from sixsentences_server.connectors.openalex import OpenAlexError
from sixsentences_server.core.models import WorkRecord
from sixsentences_server.corpus.duckdb_store import DuckDBCorpus
from sixsentences_server.corpus.live_openalex import LiveOpenAlexCorpus, workspace_corpus
from sixsentences_server.querylang.parser import parse_query


class FakeOpenAlex:
    def __init__(self, works: list[WorkRecord]) -> None:
        self.works = {work.id: work for work in works}
        self.searches: list[dict[str, Any]] = []
        self.filters: list[str] = []
        self.fail_filters = False

    def search(
        self,
        query_string: str,
        *,
        limit: int = 200,
        year_from: int | None = None,
        year_to: int | None = None,
    ) -> list[WorkRecord]:
        self.searches.append(
            {"query": query_string, "limit": limit, "year_from": year_from, "year_to": year_to}
        )
        return list(self.works.values())[:limit]

    def iter_works(self, oa_filter: str, *, limit: int) -> Iterator[WorkRecord]:
        self.filters.append(oa_filter)
        if self.fail_filters:
            raise OpenAlexError("synthetic outage")
        ids = oa_filter.removeprefix("openalex_id:").split("|")
        for work_id in ids[:limit]:
            if work_id in self.works:
                yield self.works[work_id]

    def get_work(self, external_id: str) -> WorkRecord | None:
        if external_id.startswith("doi:"):
            doi = external_id.removeprefix("doi:")
            return next((w for w in self.works.values() if w.doi == doi), None)
        return self.works.get(external_id)


WORKS = [
    WorkRecord(id="W1", doi="10.1234/alpha", title="Mindfulness and anxiety", year=2021),
    WorkRecord(id="W2", doi="10.1234/beta", title="Exam stress in students", year=2019),
    WorkRecord(id="W3", title="Sleep and attention", year=2015),
]


def _corpus(**kwargs: Any) -> tuple[LiveOpenAlexCorpus, FakeOpenAlex]:
    client = FakeOpenAlex(WORKS)
    return LiveOpenAlexCorpus(client, today=date(2026, 12, 5), **kwargs), client  # type: ignore[arg-type]


def test_version_names_the_live_source_and_retrieval_date() -> None:
    corpus, _client = _corpus()
    version = corpus.version()
    assert corpus.exists()
    assert version.version == "openalex-live-2026-12-05"
    assert version.works == 0
    assert version.result_cap == 5_000
    assert corpus.count() == 0
    assert "openalex" in version.sources


def test_search_compiles_the_query_and_caps_the_live_limit() -> None:
    corpus, client = _corpus(search_limit=2)

    results = corpus.search(
        parse_query('mindfulness AND "university students"'),
        limit=10_000,
        year_from=2015,
        year_to=2024,
    )

    assert [work.id for work in results] == ["W1", "W2"]
    call = client.searches[0]
    assert call["limit"] == 2
    assert (call["year_from"], call["year_to"]) == (2015, 2024)
    assert "mindfulness" in call["query"].lower()


def test_relaxed_search_is_empty_without_a_local_index() -> None:
    corpus, client = _corpus()
    assert corpus.search_relaxed(parse_query("anything")) == []
    assert client.searches == []


def test_by_ids_resolves_openalex_ids_in_batches_and_skips_others() -> None:
    corpus, client = _corpus()
    ids = [f"W{index}" for index in range(1, 90)] + ["pubmed:123", "W1"]

    records = corpus.by_ids(ids)

    assert sorted(work.id for work in records) == ["W1", "W2", "W3"]
    assert len(client.filters) == 3
    assert all("pubmed" not in value for value in client.filters)


def test_by_ids_tolerates_a_provider_outage() -> None:
    corpus, client = _corpus()
    client.fail_filters = True
    assert corpus.by_ids(["W1", "W2"]) == []


@pytest.mark.parametrize(
    ("arguments", "expected"),
    [
        ({"work_id": "W2"}, ["W2"]),
        ({"doi": "10.1234/ALPHA"}, ["W1"]),
        ({"work_id": "not-an-id", "doi": "nonsense"}, []),
    ],
)
def test_lookup_matches_ids_and_dois_exactly(
    arguments: dict[str, str], expected: list[str]
) -> None:
    corpus, _client = _corpus()
    assert [work.id for work in corpus.lookup(**arguments)] == expected


def test_lookup_by_title_searches_and_respects_the_limit() -> None:
    corpus, client = _corpus()
    found = corpus.lookup(title="Mindfulness and anxiety", limit=2)
    assert len(found) == 2
    assert client.searches[-1]["query"] == "Mindfulness and anxiety"


def test_an_installed_snapshot_is_preferred(corpus: DuckDBCorpus, settings: Settings) -> None:
    chosen = workspace_corpus(settings)
    assert isinstance(chosen, DuckDBCorpus)
    assert chosen.version().version == corpus.version().version


def test_without_a_snapshot_the_live_index_is_searched_with_the_operator_key(
    settings: Settings,
) -> None:
    settings.openalex_api_key = "synthetic-openalex-key"
    settings.openalex_mailto = "operator@example.org"

    chosen = workspace_corpus(settings)

    assert isinstance(chosen, LiveOpenAlexCorpus)
    assert chosen.version().version.startswith("openalex-live-")
    client = chosen._client
    assert (client.api_key, client.mailto) == ("synthetic-openalex-key", "operator@example.org")
