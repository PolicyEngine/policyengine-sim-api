"""Tests for budget-window batch state helpers."""

from typing import Any

import pytest
from policyengine_simulation_contract.budget_window_state import (
    BatchRoute,
    build_batch_status_response,
    create_initial_batch_state,
    get_batch_job_state,
    mark_batch_complete,
    mark_batch_failed,
    mark_batch_running,
    mark_child_completed,
    mark_child_failed,
    mark_child_started,
    put_batch_job_state,
)
from policyengine_simulation_contract.gateway_models import (
    BudgetWindowAnnualImpact,
    BudgetWindowBatchRequest,
    BudgetWindowBatchState,
    BudgetWindowResult,
    BudgetWindowTotals,
    PolicyEngineBundle,
)


def test_create_initial_batch_state_builds_queued_years_and_observability_id():
    request = BudgetWindowBatchRequest(
        country="us",
        region="us",
        start_year="2026",
        window_size=3,
        max_parallel=2,
        scope="macro",
        reform={},
        _telemetry={
            "submission_claim_id": "proc-123",
            "capture_mode": "disabled",
        },
    )

    state = create_initial_batch_state(
        batch_job_id="fc-parent-123",
        request=request,
        route=BatchRoute(
            version="1.500.0", app_name="policyengine-simulation-py4-10-0"
        ),
        bundle=PolicyEngineBundle(model_version="1.500.0"),
        observability_id="00000000-0000-4000-8000-000000000001",
    )

    assert state.batch_job_id == "fc-parent-123"
    assert state.status == "submitted"
    assert state.region == "us"
    assert state.target == "general"
    assert state.years == ["2026", "2027", "2028"]
    assert state.queued_years == ["2026", "2027", "2028"]
    assert "data" not in state.request_payload
    assert state.request_payload["scope"] == "macro"
    assert state.request_payload["reform"] == {}
    assert state.observability_id == "00000000-0000-4000-8000-000000000001"


LABOR_SUPPLY_REFORM = {
    "gov.simulation.labor_supply_responses.elasticities.income.all": {
        "2026-01-01.2100-12-31": -0.05
    }
}


def _ten_year_window_state(**request_overrides: Any) -> BudgetWindowBatchState:
    """Return the initial state of a 10-year window asking for 20 years at once.

    The request matches what API v1 sends for a US nationwide window;
    ``request_overrides`` replaces any of its fields.
    """
    request_fields = {
        "country": "us",
        "region": "us",
        "start_year": "2026",
        "window_size": 10,
        "max_parallel": 20,
        "scope": "macro",
        "reform": {},
    }
    request = BudgetWindowBatchRequest(**{**request_fields, **request_overrides})
    return create_initial_batch_state(
        batch_job_id="fc-parent-123",
        request=request,
        route=BatchRoute(
            version="1.500.0", app_name="policyengine-simulation-py4-10-0"
        ),
        bundle=PolicyEngineBundle(model_version="1.500.0"),
    )


def test_a_window_of_split_years_runs_at_most_four_years_at_once():
    state = _ten_year_window_state()

    assert state.max_parallel == 4
    # The stored request keeps the number the caller asked for.
    assert state.request_payload["max_parallel"] == 20


def test_a_window_of_split_years_asking_for_fewer_than_four_keeps_its_number():
    state = _ten_year_window_state(max_parallel=2)

    assert state.max_parallel == 2


@pytest.mark.parametrize(
    "request_overrides",
    [
        pytest.param({"region": "state/ca"}, id="state"),
        pytest.param({"country": "uk", "region": "uk"}, id="uk"),
        pytest.param({"segmented": False}, id="segmented-false"),
        pytest.param({"reform": LABOR_SUPPLY_REFORM}, id="labour-supply-reform"),
        pytest.param({"scope": None}, id="no-macro-scope"),
    ],
)
def test_a_window_of_unsplit_years_keeps_the_requested_number(request_overrides):
    state = _ten_year_window_state(**request_overrides)

    assert state.max_parallel == 20


def test_build_batch_status_response_computes_progress_from_completed_years():
    request = BudgetWindowBatchRequest(
        country="us",
        region="us",
        start_year="2026",
        window_size=4,
    )

    state = create_initial_batch_state(
        batch_job_id="fc-parent-123",
        request=request,
        route=BatchRoute(
            version="1.500.0", app_name="policyengine-simulation-py4-10-0"
        ),
        bundle=PolicyEngineBundle(model_version="1.500.0"),
    )
    state.completed_years = ["2026", "2027"]
    state.running_years = ["2028"]
    state.queued_years = ["2029"]

    response = build_batch_status_response(state)

    assert response.progress == 50
    assert response.completed_years == ["2026", "2027"]
    assert response.running_years == ["2028"]
    assert response.queued_years == ["2029"]


@pytest.mark.usefixtures("mock_modal")
def test_batch_state_round_trips_through_modal_dict():
    request = BudgetWindowBatchRequest(
        country="us",
        region="state/ca",
        start_year="2026",
        window_size=2,
        max_parallel=2,
        scope="macro",
        reform={"foo": True},
    )

    state = create_initial_batch_state(
        batch_job_id="fc-parent-123",
        request=request,
        route=BatchRoute(
            version="1.500.0", app_name="policyengine-simulation-py4-10-0"
        ),
        bundle=PolicyEngineBundle(model_version="1.500.0"),
    )
    put_batch_job_state(state)

    restored = get_batch_job_state("fc-parent-123")

    assert restored is not None
    assert restored.region == "state/ca"
    assert restored.target == "general"
    assert restored.request_payload["scope"] == "macro"
    assert restored.request_payload["reform"] == {"foo": True}


def test_state_transition_helpers_track_completion_path():
    request = BudgetWindowBatchRequest(
        country="us",
        region="us",
        start_year="2026",
        window_size=2,
    )

    state = create_initial_batch_state(
        batch_job_id="fc-parent-123",
        request=request,
        route=BatchRoute(
            version="1.500.0", app_name="policyengine-simulation-py4-10-0"
        ),
        bundle=PolicyEngineBundle(model_version="1.500.0"),
    )

    mark_batch_running(state)
    mark_child_started(state, year="2026", child_job_id="child-2026")
    mark_child_completed(
        state,
        year="2026",
        annual_impact=BudgetWindowAnnualImpact(
            year="2026",
            taxRevenueImpact=10,
            federalTaxRevenueImpact=7,
            stateTaxRevenueImpact=3,
            benefitSpendingImpact=5,
            budgetaryImpact=15,
        ),
    )
    mark_batch_complete(
        state,
        result=BudgetWindowResult(
            startYear="2026",
            endYear="2027",
            windowSize=2,
            annualImpacts=[
                BudgetWindowAnnualImpact(
                    year="2026",
                    taxRevenueImpact=10,
                    federalTaxRevenueImpact=7,
                    stateTaxRevenueImpact=3,
                    benefitSpendingImpact=5,
                    budgetaryImpact=15,
                )
            ],
            totals=BudgetWindowTotals(
                taxRevenueImpact=10,
                federalTaxRevenueImpact=7,
                stateTaxRevenueImpact=3,
                benefitSpendingImpact=5,
                budgetaryImpact=15,
            ),
        ),
    )

    assert state.status == "complete"
    assert state.completed_years == ["2026"]
    assert state.failed_years == []
    assert state.child_jobs["2026"].status == "complete"


def test_state_transition_helpers_track_failed_child():
    request = BudgetWindowBatchRequest(
        country="us",
        region="us",
        start_year="2026",
        window_size=2,
    )

    state = create_initial_batch_state(
        batch_job_id="fc-parent-123",
        request=request,
        route=BatchRoute(
            version="1.500.0", app_name="policyengine-simulation-py4-10-0"
        ),
        bundle=PolicyEngineBundle(model_version="1.500.0"),
    )

    mark_batch_running(state)
    mark_child_started(state, year="2027", child_job_id="child-2027")
    mark_child_failed(state, year="2027", error="boom")

    assert state.status == "running"
    assert state.failed_years == ["2027"]
    assert state.child_jobs["2027"].status == "failed"


def test_mark_child_completed_handles_missing_child_jobs_entry(caplog):
    """Complete a child that was never started without raising (regression #454).

    ``mark_child_completed`` crashed with a ``KeyError`` when transitions were
    invoked without a preceding ``mark_child_started`` call. The guard should
    synthesise a sentinel and log a warning instead of aborting the batch.
    """
    request = BudgetWindowBatchRequest(
        country="us",
        region="us",
        start_year="2026",
        window_size=1,
    )
    state = create_initial_batch_state(
        batch_job_id="fc-parent-123",
        request=request,
        route=BatchRoute(
            version="1.500.0", app_name="policyengine-simulation-py4-10-0"
        ),
        bundle=PolicyEngineBundle(model_version="1.500.0"),
    )
    # Simulate the crash-recovery path where the running/completed lists
    # were restored but child_jobs wasn't fully repopulated.
    state.running_years = ["2026"]

    with caplog.at_level(
        "WARNING", logger="policyengine_simulation_contract.budget_window_state"
    ):
        mark_child_completed(
            state,
            year="2026",
            annual_impact=BudgetWindowAnnualImpact(
                year="2026",
                taxRevenueImpact=1,
                federalTaxRevenueImpact=1,
                stateTaxRevenueImpact=0,
                benefitSpendingImpact=1,
                budgetaryImpact=2,
            ),
        )

    assert state.child_jobs["2026"].status == "complete"
    assert state.child_jobs["2026"].job_id == "unknown"
    assert state.completed_years == ["2026"]
    assert any("no prior child_jobs entry" in r.message for r in caplog.records)


def test_mark_child_failed_handles_missing_child_jobs_entry(caplog):
    request = BudgetWindowBatchRequest(
        country="us",
        region="us",
        start_year="2026",
        window_size=1,
    )
    state = create_initial_batch_state(
        batch_job_id="fc-parent-123",
        request=request,
        route=BatchRoute(
            version="1.500.0", app_name="policyengine-simulation-py4-10-0"
        ),
        bundle=PolicyEngineBundle(model_version="1.500.0"),
    )
    state.running_years = ["2026"]

    with caplog.at_level(
        "WARNING", logger="policyengine_simulation_contract.budget_window_state"
    ):
        mark_child_failed(state, year="2026", error="boom")

    assert state.child_jobs["2026"].status == "failed"
    assert state.child_jobs["2026"].error == "boom"
    assert any("no prior child_jobs entry" in r.message for r in caplog.records)


def test_mark_batch_failed_cancels_any_remaining_running_children():
    request = BudgetWindowBatchRequest(
        country="us",
        region="us",
        start_year="2026",
        window_size=2,
    )

    state = create_initial_batch_state(
        batch_job_id="fc-parent-123",
        request=request,
        route=BatchRoute(
            version="1.500.0", app_name="policyengine-simulation-py4-10-0"
        ),
        bundle=PolicyEngineBundle(model_version="1.500.0"),
    )

    mark_batch_running(state)
    mark_child_started(state, year="2026", child_job_id="child-2026")
    mark_child_started(state, year="2027", child_job_id="child-2027")
    mark_child_failed(state, year="2026", error="boom")
    mark_batch_failed(state, error="boom")

    assert state.status == "failed"
    assert state.running_years == []
    assert state.failed_years == ["2026"]
    assert state.child_jobs["2026"].status == "failed"
    assert state.child_jobs["2027"].status == "cancelled"
    assert state.child_jobs["2027"].error == "boom"
