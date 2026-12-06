"""A corpus that searches OpenAlex live, for workspaces without a local snapshot.

A pinned DuckDB snapshot makes a search replayable. A fresh installation has no
snapshot, and syncing one first is a long download of a fixed subject slice, so
systematic searches would fail until an operator built one. This store answers
the same queries from the live OpenAlex API instead. Its version names the
retrieval date, so a run records what it searched and when, and an operator can
still install a snapshot later for replayable searches.
"""

import re
from collections.abc import Iterable
from datetime import UTC, date, datetime

from sixsentences_server.config import Settings
from sixsentences_server.connectors.openalex import OpenAlexClient, OpenAlexError
from sixsentences_server.core.models import WorkRecord
from sixsentences_server.corpus.duckdb_store import DuckDBCorpus
from sixsentences_server.corpus.store import CorpusVersion
from sixsentences_server.querylang.ast import Node
from sixsentences_server.querylang.compile_openalex import compile_openalex

LIVE_SEARCH_LIMIT = 5_000
_ID_BATCH = 40
_OPENALEX_WORK_ID = re.compile(r"^W\d+$")
_DOI = re.compile(r"^10\.\d{4,9}/\S+$")


class LiveOpenAlexCorpus:
    """CorpusStore over the live OpenAlex API."""

    def __init__(
        self,
        client: OpenAlexClient,
        *,
        today: date | None = None,
        search_limit: int = LIVE_SEARCH_LIMIT,
    ) -> None:
        self._client = client
        self._today = today or datetime.now(UTC).date()
        self._search_limit = search_limit

    def exists(self) -> bool:
        """A live store is always available; failures surface per request."""
        return True

    def version(self) -> CorpusVersion:
        """Name the retrieval date instead of a snapshot generation."""
        return CorpusVersion(
            version=f"openalex-live-{self._today.isoformat()}",
            works=0,
            sources={"openalex": "live API, results as of the retrieval date"},
            result_cap=self._search_limit,
        )

    def count(self) -> int:
        """The live index has no local record count."""
        return 0

    def search(
        self,
        query: Node,
        limit: int = 10_000,
        *,
        year_from: int | None = None,
        year_to: int | None = None,
    ) -> list[WorkRecord]:
        """Run the boolean query against OpenAlex, capped at the live search limit."""
        query_string, _notes = compile_openalex(query)
        return self._client.search(
            query_string,
            limit=max(0, min(limit, self._search_limit)),
            year_from=year_from,
            year_to=year_to,
        )

    def search_relaxed(
        self,
        query: Node,
        limit: int = 10_000,
        *,
        year_from: int | None = None,
        year_to: int | None = None,
    ) -> list[WorkRecord]:
        """Lexical relaxation needs a local index; the live store offers none."""
        del query, limit, year_from, year_to
        return []

    def by_ids(self, ids: list[str]) -> list[WorkRecord]:
        """Resolve OpenAlex work ids in URL-safe batches."""
        wanted = [work_id for work_id in dict.fromkeys(ids) if _OPENALEX_WORK_ID.fullmatch(work_id)]
        records: list[WorkRecord] = []
        for batch in _batches(wanted, _ID_BATCH):
            try:
                records.extend(
                    self._client.iter_works("openalex_id:" + "|".join(batch), limit=len(batch))
                )
            except OpenAlexError:
                continue
        return records

    def lookup(
        self,
        *,
        work_id: str | None = None,
        doi: str | None = None,
        title: str | None = None,
        limit: int = 10,
    ) -> list[WorkRecord]:
        """Exact id or DOI lookups first, then a title search, like the local store."""
        found: dict[str, WorkRecord] = {}
        if work_id and _OPENALEX_WORK_ID.fullmatch(work_id):
            record = self._client.get_work(work_id)
            if record is not None:
                found[record.id] = record
        if doi and _DOI.fullmatch(doi.strip().lower()):
            record = self._client.get_work(f"doi:{doi.strip().lower()}")
            if record is not None:
                found[record.id] = record
        if title and len(found) < limit:
            try:
                for record in self._client.search(title, limit=limit):
                    found.setdefault(record.id, record)
            except OpenAlexError:
                pass
        return list(found.values())[:limit]


def _batches(items: list[str], size: int) -> Iterable[list[str]]:
    for start in range(0, len(items), size):
        yield items[start : start + size]


def workspace_corpus(settings: Settings) -> DuckDBCorpus | LiveOpenAlexCorpus:
    """The installed snapshot when there is one, otherwise the live OpenAlex index."""
    snapshot = DuckDBCorpus(settings.corpus_dir)
    if snapshot.exists():
        return snapshot
    client = OpenAlexClient(mailto=settings.openalex_mailto, api_key=settings.openalex_api_key)
    return LiveOpenAlexCorpus(client)
