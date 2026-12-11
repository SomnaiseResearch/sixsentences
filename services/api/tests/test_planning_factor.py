"""Per-provider planning factors: inert by default, applied to planning only."""

from collections.abc import Iterator
from typing import Any

import httpx
import pytest
from pydantic import ValidationError

from sixsentences_server.config import PLANNING_FACTOR_PROVIDERS, Settings, get_settings
from sixsentences_server.core.db import Org, ProviderCostRow, db_session, init_db
from sixsentences_server.core.entitlements import (
    EntitlementError,
    action_ai_spend,
    action_budget,
    action_planned_spend,
    begin_ai_action,
    check_action_cost,
    record_provider_cost,
)
from sixsentences_server.figures.service import FigureGenerationError, _post_google_chat
from sixsentences_server.llm.base import (
    BudgetExceededError,
    BudgetGovernor,
    LLMResponse,
    TaskType,
    cost_usd,
    openrouter_price_cap_of,
    planning_factor,
    projected_cost_usd,
    settled_cost_usd,
)
from sixsentences_server.llm.gemini_pricing import gemini_projected_cost_usd
from sixsentences_server.llm.providers import PROVIDERS, _openrouter_max_price

FACTORS = '{"gemini": 1.25, "openrouter": 1.08}'


@pytest.fixture()
def planning_factors(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("SIX_PROVIDER_PLANNING_FACTORS", FACTORS)
    get_settings.cache_clear()
    try:
        yield
    finally:
        get_settings.cache_clear()


def _response(provider: str, model: str, cost: float | None = None) -> LLMResponse:
    return LLMResponse(
        text="ok",
        model=model,
        provider=provider,
        input_tokens=10_000,
        output_tokens=1_000,
        cost_usd=cost,
    )


def test_every_provider_plans_with_its_own_cost_by_default() -> None:
    assert get_settings().planning_factors == {}
    assert planning_factor("gemini") == planning_factor("openrouter") == 1.0
    assert projected_cost_usd("gemini-3.6-flash", 10_000, 1_000, provider="gemini") == cost_usd(
        "gemini-3.6-flash", 10_000, 1_000
    )
    budget = BudgetGovernor(limit_usd=1)
    budget.record(TaskType.CHAT, _response("gemini", "gemini-3.6-flash"))
    assert budget.planned_spent_usd == budget.spent_usd > 0


def test_the_projected_cost_carries_the_factor_once(planning_factors: None) -> None:
    assert planning_factor("gemini") == 1.25 == planning_factor("google")
    assert planning_factor("anthropic") == 1.0
    assert projected_cost_usd(
        "gemini-3.6-flash", 10_000, 1_000, provider="gemini"
    ) == pytest.approx(1.25 * cost_usd("gemini-3.6-flash", 10_000, 1_000))
    model = "deepseek/deepseek-v4-flash"
    input_cap, output_cap = openrouter_price_cap_of(model)
    raw = (10_000 * input_cap + 1_000 * output_cap) / 1e6
    assert projected_cost_usd(model, 10_000, 1_000, provider="openrouter") == pytest.approx(
        1.08 * raw
    )


def test_provider_price_limits_and_recorded_spend_never_carry_it(planning_factors: None) -> None:
    model = "deepseek/deepseek-v4-flash"
    input_cap, output_cap = openrouter_price_cap_of(model)
    assert _openrouter_max_price(model) == {
        "prompt": input_cap,
        "completion": output_cap,
        "request": 0.0,
    }
    raw_cap = (10_000 * input_cap + 1_000 * output_cap) / 1e6
    assert settled_cost_usd(_response("openrouter", model)) == pytest.approx(raw_cap)
    assert settled_cost_usd(_response("openrouter", model, 0.002)) == 0.002
    assert settled_cost_usd(_response("gemini", "gemini-3.6-flash")) == cost_usd(
        "gemini-3.6-flash", 10_000, 1_000
    )


def test_the_budget_governor_plans_with_scaled_spend(planning_factors: None) -> None:
    budget = BudgetGovernor(limit_usd=0.05)
    budget.record(TaskType.CHAT, _response("gemini", "gemini-3.6-flash"))
    spent = cost_usd("gemini-3.6-flash", 10_000, 1_000)
    assert budget.spent_usd == pytest.approx(spent)
    assert budget.planned_spent_usd == pytest.approx(1.25 * spent)
    assert budget.by_task == {"chat": pytest.approx(spent)}
    headroom = 0.05 - 1.25 * spent
    budget.check(headroom - 1e-9)
    with pytest.raises(BudgetExceededError):
        budget.check(headroom + 1e-6)


def test_durable_actions_plan_with_scaled_spend_and_record_provider_costs(
    settings: Settings, planning_factors: None
) -> None:
    init_db()
    with db_session() as session:
        org = Org(name="Synthetic planning", plan="community")
        session.add(org)
        session.flush()
        action = begin_ai_action(
            session, org, action="figure", resource_type="figure", resource_id="synthetic"
        )
        for provider, cost in (("google", 0.4), ("openrouter", 0.1)):
            record_provider_cost(
                session,
                org_id=org.id,
                action_id=action.action_id,
                resource_type="figure",
                resource_id="synthetic",
                task="figure_render",
                provider=provider,
                model="synthetic",
                cost_usd=cost,
            )
        session.flush()
        assert sorted(row.cost_usd for row in session.query(ProviderCostRow).all()) == [0.1, 0.4]
        assert action_ai_spend(session, action.action_id) == pytest.approx(0.5)
        assert action_planned_spend(session, action.action_id) == pytest.approx(0.608)
        budget = action_budget(session, action.action_id)
        assert (budget.spent_usd, budget.planned_spent_usd) == (
            pytest.approx(0.5),
            pytest.approx(0.608),
        )
        limit = action.cost_limit_usd
        check_action_cost(session, action.action_id, limit - 0.608 - 1e-6)
        with pytest.raises(EntitlementError):
            check_action_cost(session, action.action_id, limit - 0.5)


def test_direct_gemini_guards_admit_the_planned_cost_and_record_the_provider_cost(
    monkeypatch: pytest.MonkeyPatch, planning_factors: None
) -> None:
    monkeypatch.setenv("SIX_GEMINI_API_KEY", "key")
    monkeypatch.setenv("SIX_GEMINI_DATA_PROCESSING_CONFIRMED", "1")
    get_settings.cache_clear()

    def fake_post(*_args: Any, **_kwargs: Any) -> httpx.Response:
        return httpx.Response(500)

    monkeypatch.setattr(httpx, "post", fake_post)
    admitted: list[float] = []
    recorded: list[float] = []
    with pytest.raises(FigureGenerationError, match="having trouble"):
        _post_google_chat(
            [{"role": "user", "content": "plan the figure"}],
            api_key="key",
            model="gemini-3.6-flash",
            max_tokens=1_000,
            timeout=30.0,
            before_request=admitted.append,
            on_cost=lambda _task, _model, cost, _source: recorded.append(cost),
        )
    reserve = gemini_projected_cost_usd("gemini-3.6-flash", 512 + len(b"plan the figure"), 1_000)
    assert admitted == [pytest.approx(1.25 * reserve)]
    assert recorded == [pytest.approx(reserve)]


@pytest.mark.parametrize(
    "raw",
    [
        "not json",
        "[1.05]",
        '{"gemini": 0.9}',
        '{"gemini": 105}',
        '{"gemini": true}',
        '{"gemini": "1.05"}',
        '{"Gemini": 1.05}',
        '{"gemni": 1.05}',
        '{"google": 1.05, "gemini": 1.1}',
        '{"gemini": NaN}',
    ],
)
def test_invalid_planning_factors_stop_the_process(raw: str) -> None:
    with pytest.raises(ValidationError, match="provider_planning_factors|planning factor"):
        Settings(provider_planning_factors=raw)


def test_valid_planning_factors_parse() -> None:
    settings = Settings(provider_planning_factors=' {"openrouter": 1.055, "gemini": 1} ')
    assert settings.planning_factors == {"gemini": 1.0, "openrouter": 1.055}
    assert Settings(provider_planning_factors="").planning_factors == {}
    assert Settings(provider_planning_factors='{"google": 1.2}').planning_factors == {"gemini": 1.2}


def test_planning_factors_name_exactly_the_routed_providers() -> None:
    assert set(PROVIDERS) == PLANNING_FACTOR_PROVIDERS
