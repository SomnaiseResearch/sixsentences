"""The answer's share of a question's budget: planning, fitting, optional steps and notices."""

from __future__ import annotations

import json
from typing import Any

import pytest

from sixsentences_server.agent.actions import propose_workspace_actions
from sixsentences_server.chat.editing.annotation import _annotate_pages, annotation_cost
from sixsentences_server.chat.editing.tables import (
    _extract_data_table,
    table_extraction_cost,
    table_output_chars,
)
from sixsentences_server.core.models import WorkRecord
from sixsentences_server.llm.base import (
    BudgetExceededError,
    BudgetGovernor,
    LLMCancelledError,
    ModelRef,
    TaskType,
)
from sixsentences_server.llm.mock import MockClient
from sixsentences_server.llm.pool import LLMPool, RoutingConfig
from sixsentences_server.llm.privacy import PRIVATE_DEFAULT_MODEL
from sixsentences_server.pipeline.ask_budget import (
    ANSWER_MAX_TOKENS,
    CAPACITY_MESSAGES,
    MIN_ANSWER_SOURCES,
    AnswerBudget,
    capacity_message,
    skip_notice,
)

_WORKS = [
    WorkRecord(id=f"S{index}", title=f"Sleep study {index}", abstract="x " * 250, year=2024)
    for index in range(1, 71)
]


def _render(works: list[WorkRecord]) -> str:
    return "\n\n".join(f"[{work.id}] {work.title}\n{work.abstract}" for work in works)


def _budget(limit: float, *, fallback: str = PRIVATE_DEFAULT_MODEL) -> AnswerBudget:
    flash = ModelRef("gemini", PRIVATE_DEFAULT_MODEL)
    pool = LLMPool(
        clients={"gemini": MockClient()},
        routing=RoutingConfig(
            synthesis=flash, adjudication=ModelRef("gemini", fallback), screening=[flash]
        ),
        budget=BudgetGovernor(limit_usd=limit),
    )
    return AnswerBudget(pool, system="Answer from the sources.", render=_render)


def _parts() -> list[str]:
    return ["", "Question: Does exercise improve sleep?"]


def test_the_notice_names_every_skipped_step_in_one_sentence_of_the_answer_language() -> None:
    assert skip_notice([], "en") == ""
    assert skip_notice(["table"], "en") == (
        "The comparison table did not fit this question's AI capacity, so it was skipped."
    )
    assert skip_notice(["table", "reader", "claim_check"], "en") == (
        "The comparison table, opening the paper and the check of the cited claims did not "
        "fit this question's AI capacity, so they were skipped."
    )
    assert skip_notice(["table", "reader"], "de") == (
        "Die Vergleichstabelle und das Öffnen des Papers passten nicht in das KI-Kontingent "
        "dieser Frage und wurden übersprungen."
    )
    assert skip_notice(["workspace"], "de") == (
        "Der ausführliche Vorschlag für den Arbeitsbereich passte nicht in das KI-Kontingent "
        "dieser Frage und wurde übersprungen."
    )
    assert skip_notice(["web"], "fr").startswith("The web research did not fit")
    assert capacity_message("de") in CAPACITY_MESSAGES
    assert capacity_message("fr") == capacity_message("en")


def test_the_answer_lists_as_many_ranked_sources_as_the_budget_can_carry() -> None:
    budget = _budget(0.05)
    count = budget.fit(_parts(), _WORKS, 0)

    assert count is not None and MIN_ANSWER_SOURCES <= count < len(_WORKS)
    fitted = "\n\n".join([budget.sources(_WORKS, count), _parts()[1]])
    one_more = "\n\n".join([budget.sources(_WORKS, count + 1), _parts()[1]])
    available = budget.pool.budget.available_usd()
    assert budget.cost(fitted) <= available < budget.cost(one_more)
    assert f"Only the strongest {count} of the 70 retrieved sources" in fitted
    assert _budget(10.0).fit(_parts(), _WORKS, 0) == len(_WORKS)
    assert "Only the strongest" not in _budget(10.0).sources(_WORKS, len(_WORKS))


def test_other_parts_are_measured_before_the_sources_are_sized() -> None:
    plain = _budget(0.05).fit(_parts(), _WORKS, 0)
    attached = _budget(0.05).fit(["Attached document [A1]\n" + "y" * 8_000, *_parts()], _WORKS, 1)

    assert plain is not None and attached is not None
    assert attached < plain


def test_an_answer_that_cannot_hold_even_the_floor_does_not_fit() -> None:
    assert _budget(0.01).fit(_parts(), _WORKS, 0) is None
    assert _budget(0.05).fit(["Question: hello"], [], None) == 0
    assert _budget(0.001).fit(["Question: hello"], [], None) is None


def test_an_optional_step_runs_beside_the_held_share_and_releases_it() -> None:
    budget = _budget(0.2)
    budget.plan(_parts(), _WORKS, 0)
    share = budget.share()
    seen: list[float] = []

    with budget.optional("table", cost=0.01) as allowed:
        assert allowed
        seen.append(budget.pool.budget.reserved_usd)

    assert seen == [pytest.approx(share)]
    assert budget.pool.budget.reserved_usd == 0
    assert budget.skipped == []


def test_a_step_that_does_not_fit_beside_the_share_is_skipped_before_it_spends() -> None:
    budget = _budget(0.05)
    budget.plan(_parts(), _WORKS, 0)

    with budget.optional("reader", cost=0.02, priority=False) as allowed:
        ran = allowed
    with budget.optional("read_sources", adds=40_000) as allowed:
        read = allowed

    assert not ran and not read
    assert budget.skipped == ["reader", "read_sources"]
    assert budget.pool.budget.reserved_usd == 0


def test_a_step_the_user_asked_for_competes_only_with_sources_beyond_the_minimum() -> None:
    budget = _budget(0.05)
    budget.plan(_parts(), _WORKS, 0)

    assert budget.share() < budget.share(priority=False)
    assert budget.afford(0.02)
    assert not budget.afford(0.02, priority=False)
    assert f"Only the strongest {MIN_ANSWER_SOURCES} of the 70" in budget.minimum


def test_a_share_that_cannot_be_held_skips_the_step() -> None:
    budget = _budget(0.05)
    budget.plan(_parts(), _WORKS, 0)
    budget.pool.budget.spent_usd = 0.049
    budget.pool.budget.planned_spent_usd = 0.049

    with budget.optional("web") as allowed:
        ran = allowed

    assert not ran
    assert budget.skipped == ["web"]


def test_a_refusal_inside_a_step_skips_it_and_keeps_what_it_finished() -> None:
    budget = _budget(0.2)
    budget.plan(_parts(), _WORKS, 0)
    finished: list[str] = []

    with budget.optional("web") as allowed:
        assert allowed
        finished.append("first search")
        with budget.pool.budget.reserve(1.0):
            finished.append("never")

    assert finished == ["first search"]
    assert budget.skipped == ["web"]
    assert budget.pool.budget.reserved_usd == 0


def test_a_step_failing_for_another_reason_is_not_reported_as_over_capacity() -> None:
    budget = _budget(0.2)
    budget.plan(_parts(), _WORKS, 0)

    with budget.optional("table", cost=0.001) as allowed:
        assert allowed
        try:
            raise ValueError("the provider returned no table")
        except ValueError:
            pass
    with pytest.raises(RuntimeError), budget.optional("reader", cost=0.001):
        raise RuntimeError("outage")

    assert budget.skipped == []
    assert budget.pool.budget.reserved_usd == 0


def test_a_cancelled_step_releases_the_share() -> None:
    budget = _budget(0.2)
    budget.plan(_parts(), _WORKS, 0)

    def cancelled_step() -> str:
        with budget.optional("reader", cost=0.001) as allowed:
            if allowed:
                return "cancelled"
        return "finished"

    assert cancelled_step() == "cancelled"
    assert budget.pool.budget.reserved_usd == 0
    assert budget.skipped == []


def test_what_a_step_added_grows_the_share_of_later_steps() -> None:
    budget = _budget(0.2)
    budget.plan(_parts(), _WORKS, 0)
    before = budget.share()
    budget.added.append(json.dumps({"rows": [["S1", "x" * 2_000]]}))

    assert budget.share() > before
    assert budget.share(adds=5_000) > budget.share()


def test_the_table_and_reader_costs_are_projected_before_they_start() -> None:
    budget = _budget(10.0)
    cost = table_extraction_cost(budget.pool, _WORKS[:14], ["design"], {}, objective="sleep")
    smaller = table_extraction_cost(budget.pool, _WORKS[:2], ["design"], {}, objective="sleep")
    assert cost > smaller > 0
    assert table_extraction_cost(budget.pool, _WORKS[:1], ["design"], {}) == 0.0
    assert table_output_chars(["design"], 2) < table_output_chars(["a", "b", "c"], 2)
    reader_cost, reader_tokens = annotation_cost(budget.pool, "sleep")
    assert reader_cost > 0 and reader_tokens == 4000


def test_a_refused_corrective_pass_keeps_the_paid_highlights() -> None:
    page = "Regular aerobic exercise improved the sleep quality of older adults markedly. " * 3

    class Pool:
        def __init__(self) -> None:
            self.calls = 0

        def complete(self, _task: TaskType, **_kwargs: Any) -> Any:
            self.calls += 1
            if self.calls > 1:
                raise BudgetExceededError("refused")
            quote = page[:120]
            text = json.dumps({"highlights": [{"page": 1, "quote": quote, "note": "key"}]})
            return type("Response", (), {"text": text})()

    pool = Pool()
    highlights = _annotate_pages(pool, "sleep", [page])  # type: ignore[arg-type]

    assert pool.calls == 2
    assert [highlight["page"] for highlight in highlights] == [1]


def test_the_notice_says_when_a_step_stopped_early_rather_than_was_skipped() -> None:
    assert skip_notice([], "en", ["web"]) == (
        "The web research stopped early because this question's AI capacity ran out."
    )
    assert skip_notice(["table"], "en", ["read_sources"]) == (
        "The comparison table did not fit this question's AI capacity, so it was skipped, "
        "and reading the full texts stopped early for the same reason."
    )
    assert skip_notice(["table"], "de", ["web"]) == (
        "Die Vergleichstabelle passte nicht in das KI-Kontingent dieser Frage und wurde "
        "übersprungen; die Webrecherche wurde aus demselben Grund vorzeitig beendet."
    )
    assert skip_notice([], "de", ["read_sources"]) == (
        "Das Lesen der Volltexte wurde vorzeitig beendet, da das KI-Kontingent dieser Frage "
        "nicht ausreichte."
    )
    budget = _budget(1.0)
    budget.skip("web")
    budget.skip("web", partial=True)
    assert (budget.skipped, budget.stopped) == ([], ["web"])


def test_a_fallback_fit_sizes_the_answer_for_the_pricier_route() -> None:
    budget = _budget(0.05, fallback="gemini-3.1-pro-preview")
    first = budget.fit(_parts(), _WORKS, 0)
    fallback = budget.fit(_parts(), _WORKS, 0, fallback=True)

    assert first is not None and fallback is not None
    assert MIN_ANSWER_SOURCES <= fallback < first
    prompt = "\n\n".join([budget.sources(_WORKS, fallback), _parts()[1]])
    pro = budget.pool.projected_cost(
        TaskType.CHAT,
        system=budget.system,
        prompt=prompt,
        max_tokens=ANSWER_MAX_TOKENS,
        fallback=True,
    )
    assert pro == budget.cost(prompt, fallback=True) > budget.cost(prompt)


def test_a_cancellation_raised_inside_a_step_releases_the_share() -> None:
    budget = _budget(0.2)
    budget.plan(_parts(), _WORKS, 0)

    with pytest.raises(LLMCancelledError), budget.optional("web") as allowed:
        assert allowed
        assert budget.pool.budget.reserved_usd > 0
        raise LLMCancelledError("stopped by the user")

    assert budget.pool.budget.reserved_usd == 0
    assert budget.skipped == []


def test_a_table_or_proposal_refusal_reaches_the_guard_only_when_asked() -> None:
    budget = _budget(0.000_1)
    columns = ["design"]

    assert _extract_data_table(budget.pool, _WORKS[:3], columns, {}) is None
    with pytest.raises(BudgetExceededError):
        _extract_data_table(budget.pool, _WORKS[:3], columns, {}, propagate_budget=True)
    request = "Create a survey about sleep quality in adults."
    assert propose_workspace_actions(budget.pool, request)
    with pytest.raises(BudgetExceededError):
        propose_workspace_actions(budget.pool, request, propagate_budget=True)
