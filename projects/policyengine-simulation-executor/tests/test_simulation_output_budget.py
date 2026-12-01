"""Budget totals from weighted output frames, as the worker's simulations hold them."""

from __future__ import annotations

import logging
from types import SimpleNamespace

import numpy as np
import pytest
from fixtures.weighted_frames import weighted_entity_frame
from policyengine_simulation_executor.simulation_output_budget import (
    build_budgetary_impact,
    build_detailed_budget,
    configure_budget_total_variables,
)

COMMON_LOGGER = "policyengine_simulation_executor.simulation_output_common"


def _simulation(columns: dict[str, list[float]]):
    """Build a simulation whose household output is a policyengine MicroDataFrame."""
    household = weighted_entity_frame(columns)
    return SimpleNamespace(
        output_dataset=SimpleNamespace(data=SimpleNamespace(household=household))
    )


def _households(weights: list[float], tax: list[float]):
    return _simulation(
        {
            "household_weight": weights,
            "household_net_income": [100.0, 200.0],
            "household_tax": tax,
            "household_benefits": [5.0, 10.0],
            "household_state_income_tax": [2.0, 3.0],
        }
    )


def test_households_counts_each_weight_once_on_weighted_frames():
    baseline = _simulation(
        {
            "household_weight": [1.0, 2.0],
            "household_net_income": [100.0, 200.0],
            "household_tax": [20.0, 40.0],
            "household_benefits": [5.0, 10.0],
            "household_state_income_tax": [2.0, 3.0],
        }
    )
    reform = _simulation(
        {
            "household_weight": [1.0, 2.0],
            "household_net_income": [120.0, 210.0],
            "household_tax": [25.0, 50.0],
            "household_benefits": [4.0, 8.0],
            "household_state_income_tax": [4.0, 6.0],
        }
    )

    budget = build_budgetary_impact("us", baseline, reform)

    # Households weighted 1 and 2 are 3 households, not 1² + 2² = 5.
    assert budget.households == 3.0
    # The other totals stay weighted sums, Σ weight * value.
    assert budget.baseline_net_income == 500.0
    assert budget.tax_revenue_impact == 25.0
    assert budget.state_tax_revenue_impact == 8.0


def _employer_ni_cut():
    """Two households under a cut in the employer NI rate, as the UK model scores it.

    Each household's employer NI (10 and 20) goes to zero and, as the model's
    default incidence has it, into gross pay. ``household_tax``, the income
    tax and employee NI the household pays, rises by the tax on that pay (3
    and 6); ``gov_tax``, which also holds employer NI, falls. Universal Credit
    falls a little with the higher pay.
    """
    baseline = _simulation(
        {
            "household_weight": [1.0, 2.0],
            "household_net_income": [100.0, 200.0],
            "household_tax": [20.0, 40.0],
            "household_benefits": [5.0, 10.0],
            "gov_tax": [30.0, 60.0],
            "gov_spending": [5.0, 10.0],
        }
    )
    reform = _simulation(
        {
            "household_weight": [1.0, 2.0],
            "household_net_income": [106.0, 212.0],
            "household_tax": [23.0, 46.0],
            "household_benefits": [4.0, 8.0],
            "gov_tax": [23.0, 46.0],
            "gov_spending": [4.0, 8.0],
        }
    )
    return baseline, reform


def test_uk_budget_totals_the_government_accounts_which_count_employer_ni():
    baseline, reform = _employer_ni_cut()

    budget = build_budgetary_impact("uk", baseline, reform)

    # From household_tax and household_benefits the cut would read as a
    # saving: 1 * 3 + 2 * 6 more tax and 1 * 1 + 2 * 2 less spending, +20.
    # gov_tax also loses the employer NI, so the cut costs 30.
    assert budget.tax_revenue_impact == 1.0 * (23.0 - 30.0) + 2.0 * (46.0 - 60.0)
    assert budget.benefit_spending_impact == 1.0 * (4.0 - 5.0) + 2.0 * (8.0 - 10.0)
    assert budget.budgetary_impact == -30.0
    assert budget.state_tax_revenue_impact == 0.0
    assert budget.households == 3.0
    assert budget.baseline_net_income == 500.0


def test_uk_runs_request_the_government_accounts_and_others_nothing():
    uk_baseline = SimpleNamespace(extra_variables={"person": ["age"]})
    uk_reform = SimpleNamespace(extra_variables=None)
    us = SimpleNamespace(extra_variables={})

    configure_budget_total_variables("uk", uk_baseline, uk_reform)
    configure_budget_total_variables("UK", uk_baseline)
    configure_budget_total_variables("us", us)

    # Added once each, beside the extras a simulation already had.
    assert uk_baseline.extra_variables == {
        "person": ["age"],
        "household": ["gov_tax", "gov_spending"],
    }
    assert uk_reform.extra_variables == {"household": ["gov_tax", "gov_spending"]}
    # household_tax and household_benefits are policyengine's default outputs.
    assert us.extra_variables == {}


def _mismatched_weight_warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [
        record.getMessage()
        for record in caplog.records
        if record.name == COMMON_LOGGER
        and record.levelno == logging.WARNING
        and "different weights" in record.getMessage()
    ]


def test_change_totals_warn_when_baseline_and_reform_are_weighted_differently(
    caplog: pytest.LogCaptureFixture,
):
    baseline = _households([1.0, 2.0], tax=[20.0, 40.0])
    reform = _households([2.0, 1.0], tax=[25.0, 50.0])

    with caplog.at_level(logging.WARNING, logger=COMMON_LOGGER):
        budget = build_budgetary_impact("us", baseline, reform)

    # reform - baseline is weighted by the reform's weights alone, and the
    # total is still published.
    expected_change = 2.0 * (25.0 - 20.0) + 1.0 * (50.0 - 40.0)
    assert budget.tax_revenue_impact == pytest.approx(expected_change)
    warnings = _mismatched_weight_warnings(caplog)
    assert warnings
    assert all("household frames" in warning for warning in warnings)


def test_change_totals_accept_weights_after_a_float32_round_trip(
    caplog: pytest.LogCaptureFixture,
):
    weights = [1.1, 2.3]
    stored_weights = np.asarray(weights, dtype=np.float32).astype(float).tolist()
    baseline = _households(weights, tax=[20.0, 40.0])
    reform = _households(stored_weights, tax=[25.0, 50.0])

    with caplog.at_level(logging.WARNING, logger=COMMON_LOGGER):
        budget = build_budgetary_impact("us", baseline, reform)

    assert _mismatched_weight_warnings(caplog) == []

    # The change is weighted by the reform's (round-tripped) weights.
    expected_change = stored_weights[0] * (25.0 - 20.0) + stored_weights[1] * (
        50.0 - 40.0
    )
    assert budget.tax_revenue_impact == pytest.approx(expected_change)


def _program_statistics(rows: list[dict]) -> SimpleNamespace:
    """Build an analysis whose program statistics are the given rows."""
    return SimpleNamespace(program_statistics=rows)


def test_detailed_budget_carries_each_programs_tax_flag():
    # Report 4738: Universal Credit and Scottish Child Payment are benefits, so
    # consumers sign them as spending without a list of their own.
    analysis = _program_statistics(
        [
            {
                "program_name": "universal_credit",
                "is_tax": False,
                "baseline_total": 82_244.8e6,
                "reform_total": 81_311.3e6,
                "change": -933.5e6,
            },
            {
                "program_name": "scottish_child_payment",
                "is_tax": False,
                "baseline_total": 600e6,
                "reform_total": 575e6,
                "change": -25e6,
            },
            {
                "program_name": "income_tax",
                "is_tax": True,
                "baseline_total": 300e9,
                "reform_total": 300e9,
                "change": 0.0,
            },
        ]
    )

    budget = build_detailed_budget(analysis).root

    assert budget["universal_credit"].is_tax is False
    assert budget["scottish_child_payment"].is_tax is False
    assert budget["scottish_child_payment"].difference == -25e6
    assert budget["income_tax"].is_tax is True


def test_detailed_budget_leaves_the_tax_flag_unset_when_rows_have_none():
    analysis = _program_statistics(
        [
            {
                "program_name": "universal_credit",
                "baseline_total": 2.0,
                "reform_total": 1.0,
                "change": -1.0,
            }
        ]
    )

    budget = build_detailed_budget(analysis).root

    assert budget["universal_credit"].is_tax is None
    assert budget["universal_credit"].model_dump()["is_tax"] is None
