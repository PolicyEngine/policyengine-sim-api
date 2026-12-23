"""Budget totals from weighted output frames, as the worker's simulations hold them."""

from __future__ import annotations

import logging
from types import SimpleNamespace

import numpy as np
import policyengine_uk
import pytest
from fixtures.weighted_frames import weighted_entity_frame
from policyengine_simulation_executor.simulation_output_budget import (
    UK_SPENDING_TERMS,
    build_budgetary_impact,
    build_detailed_budget,
    configure_budget_total_variables,
)
from policyengine_uk.variables.gov.gov_spending import GOV_SPENDING_VARIABLES
from policyengine_uk.variables.household.income.household_benefits import (
    HOUSEHOLD_BENEFIT_VARIABLES,
)

COMMON_LOGGER = "policyengine_simulation_executor.simulation_output_common"


# The person-level federal employer payroll taxes the US tax figure adds to
# ``household_tax``.
EMPLOYER_TAX_VARIABLES = (
    "employer_social_security_tax",
    "employer_medicare_tax",
    "employer_federal_unemployment_tax",
)


def _simulation(
    columns: dict[str, list[float]],
    lifetime_isa_bonus: tuple[float, ...] = (0.0, 0.0),
    employer_taxes: tuple[tuple[float, ...], ...] = ((0.0, 0.0),) * 3,
):
    """Build a simulation whose outputs are policyengine MicroDataFrames.

    ``columns`` are the household output. People are weighted 1 and 2 and hold
    ``lifetime_isa_bonus``, which the UK's spending counts, and the federal
    employer payroll taxes, in the order of ``EMPLOYER_TAX_VARIABLES``, which
    the US tax figure counts.
    """
    rows = len(next(iter(columns.values())))
    household = weighted_entity_frame(
        {"other_public_spending_budget_change": [0.0] * rows, **columns}
    )
    person = weighted_entity_frame(
        {
            "lifetime_isa_bonus": list(lifetime_isa_bonus),
            **{
                variable: list(values)
                for variable, values in zip(
                    EMPLOYER_TAX_VARIABLES, employer_taxes, strict=True
                )
            },
        },
        entity="person",
    )
    return SimpleNamespace(
        output_dataset=SimpleNamespace(
            data=SimpleNamespace(household=household, person=person)
        )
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


def _us_employer_payroll_tax_rise():
    """Two US households, one person each, weighted 1 and 2 on both entities.

    Under the reform each household's ``household_tax`` rises by 100 and each
    person's employer Social Security, Medicare and federal unemployment taxes
    by 30, 7 and 1; each household's benefits rise by 10.
    """
    baseline = _simulation(
        {
            "household_weight": [1.0, 2.0],
            "household_net_income": [100.0, 200.0],
            "household_tax": [20.0, 40.0],
            "household_benefits": [5.0, 10.0],
            "household_state_income_tax": [2.0, 3.0],
        },
        employer_taxes=((50.0, 60.0), (10.0, 12.0), (4.0, 4.0)),
    )
    reform = _simulation(
        {
            "household_weight": [1.0, 2.0],
            "household_net_income": [100.0, 200.0],
            "household_tax": [120.0, 140.0],
            "household_benefits": [15.0, 20.0],
            "household_state_income_tax": [2.0, 3.0],
        },
        employer_taxes=((80.0, 90.0), (17.0, 19.0), (5.0, 5.0)),
    )
    return baseline, reform


def test_us_tax_revenue_impact_counts_federal_employer_payroll_tax():
    baseline, reform = _us_employer_payroll_tax_rise()

    budget = build_budgetary_impact("us", baseline, reform)

    # 100 of household tax and 30 + 7 + 1 of employer tax for each household
    # and its person, both weighted 1 and 2.
    weights = 1.0 + 2.0
    assert budget.tax_revenue_impact == pytest.approx(138.0 * weights)
    assert budget.benefit_spending_impact == pytest.approx(10.0 * weights)
    assert budget.budgetary_impact == pytest.approx(
        budget.tax_revenue_impact - budget.benefit_spending_impact
    )
    assert budget.state_tax_revenue_impact == 0.0


def test_us_employer_payroll_tax_is_summed_with_the_peoples_own_weights():
    # Two people in the first household and one in the second, each weighted
    # differently from their household.
    def simulation(household_tax, employer_social_security_tax):
        household = weighted_entity_frame(
            {
                "household_weight": [1.0, 2.0],
                "household_net_income": [100.0, 200.0],
                "household_tax": household_tax,
                "household_benefits": [0.0, 0.0],
                "household_state_income_tax": [0.0, 0.0],
            }
        )
        person = weighted_entity_frame(
            {
                "person_weight": [3.0, 5.0, 7.0],
                "employer_social_security_tax": employer_social_security_tax,
                "employer_medicare_tax": [0.0, 0.0, 0.0],
                "employer_federal_unemployment_tax": [0.0, 0.0, 0.0],
            },
            entity="person",
        )
        return SimpleNamespace(
            output_dataset=SimpleNamespace(
                data=SimpleNamespace(household=household, person=person)
            )
        )

    budget = build_budgetary_impact(
        "us",
        simulation([20.0, 40.0], [10.0, 10.0, 10.0]),
        simulation([21.0, 42.0], [11.0, 12.0, 14.0]),
    )

    # Households: 1 x 1 + 2 x 2. People: 3 x 1 + 5 x 2 + 7 x 4.
    assert budget.tax_revenue_impact == pytest.approx(5.0 + 41.0)


def test_uk_tax_revenue_impact_is_unchanged_by_the_us_terms():
    # The UK model has no such variables; a frame that held changing ones
    # would still not move the UK's figure, which reads gov_tax alone.
    before = ((0.0, 0.0), (0.0, 0.0), (0.0, 0.0))
    after = ((30.0, 30.0), (7.0, 7.0), (1.0, 1.0))
    baseline, reform = _employer_ni_cut(employer_taxes=(before, after))

    budget = build_budgetary_impact("uk", baseline, reform)

    assert budget.tax_revenue_impact == 1.0 * (23.0 - 30.0) + 2.0 * (46.0 - 60.0)
    assert budget.budgetary_impact == -30.0


def _employer_ni_cut(
    employer_taxes: tuple[tuple[tuple[float, ...], ...], ...] = (
        ((0.0, 0.0),) * 3,
        ((0.0, 0.0),) * 3,
    ),
):
    """Two households under a cut in the employer NI rate, as the UK model scores it.

    Each household's employer NI (10 and 20) goes to zero and, as the model's
    default incidence has it, into gross pay. ``household_tax``, the income
    tax and employee NI the household pays, rises by the tax on that pay (3
    and 6); ``gov_tax``, which also holds employer NI, falls. Universal Credit
    falls a little with the higher pay. ``employer_taxes`` gives the people's
    US federal employer payroll taxes under the baseline and the reform, all
    zero unless given.
    """
    baseline = _simulation(
        {
            "household_weight": [1.0, 2.0],
            "household_net_income": [100.0, 200.0],
            "household_tax": [20.0, 40.0],
            "household_benefits": [5.0, 10.0],
            "gov_tax": [30.0, 60.0],
        },
        employer_taxes=employer_taxes[0],
    )
    reform = _simulation(
        {
            "household_weight": [1.0, 2.0],
            "household_net_income": [106.0, 212.0],
            "household_tax": [23.0, 46.0],
            "household_benefits": [4.0, 8.0],
            "gov_tax": [23.0, 46.0],
        },
        employer_taxes=employer_taxes[1],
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


def test_uk_spending_adds_the_terms_gov_spending_adds_to_household_benefits():
    columns = {
        "household_weight": [1.0, 2.0],
        "household_net_income": [100.0, 200.0],
        "household_tax": [20.0, 40.0],
        "household_benefits": [5.0, 10.0],
        "gov_tax": [30.0, 60.0],
    }
    baseline = _simulation(columns, lifetime_isa_bonus=(1.0, 0.0))
    reform = _simulation(
        {**columns, "other_public_spending_budget_change": [3.0, 4.0]},
        lifetime_isa_bonus=(2.0, 0.5),
    )

    budget = build_budgetary_impact("uk", baseline, reform)

    # Households and people are both weighted 1 and 2. The household benefits
    # don't change; the public spending and the Lifetime ISA bonus do.
    assert budget.benefit_spending_impact == pytest.approx(
        1.0 * 3.0 + 2.0 * 4.0 + 1.0 * (2.0 - 1.0) + 2.0 * (0.5 - 0.0)
    )
    assert budget.tax_revenue_impact == 0.0
    assert budget.budgetary_impact == -budget.benefit_spending_impact


def test_uk_spending_terms_are_what_gov_spending_adds_to_household_benefits():
    # The spending total rests on these being the only terms ``gov_spending``
    # adds to the household benefits. If policyengine-uk's lists change, this
    # fails, so that the total is updated with them.
    assert set(HOUSEHOLD_BENEFIT_VARIABLES) <= set(GOV_SPENDING_VARIABLES)
    beyond = set(GOV_SPENDING_VARIABLES) - set(HOUSEHOLD_BENEFIT_VARIABLES)
    assert beyond == {
        variable
        for _, variable in UK_SPENDING_TERMS
        if variable != "household_benefits"
    }


def _uk_model_simulation(reform: dict[str, float] | None):
    """Return the installed UK model's outputs for two made-up households.

    A worker with a child, who gets Child Benefit and has a Lifetime ISA, and a
    pensioner, in 2026, weighted 1 and 2. The person outputs are weighted as
    the household they are in.
    """
    year = 2026
    model = policyengine_uk.Simulation(
        situation={
            "people": {
                "worker": {
                    "age": {year: 40},
                    "employment_income": {year: 30_000.0},
                    "lifetime_isa_payments": {year: 4_000.0},
                },
                "child": {"age": {year: 6}},
                "pensioner": {
                    "age": {year: 75},
                    "state_pension_reported": {year: 11_500.0},
                },
            },
            "benunits": {
                "family": {"members": ["worker", "child"]},
                "older": {"members": ["pensioner"]},
            },
            "households": {
                "family": {"members": ["worker", "child"]},
                "older": {"members": ["pensioner"]},
            },
        },
        reform=reform,
    )
    values = {
        variable: [float(value) for value in model.calculate(variable, year)]
        for variable in (
            "household_net_income",
            "household_tax",
            "household_benefits",
            "gov_tax",
            # Not read by the total. The tests compare the total with it, and
            # a total that did read it fails on its value.
            "gov_spending",
            "other_public_spending_budget_change",
        )
    }
    people = model.calculate("lifetime_isa_bonus", year)
    person = weighted_entity_frame(
        {
            "lifetime_isa_bonus": [float(value) for value in people],
            "person_weight": [1.0, 1.0, 2.0],
        },
        entity="person",
    )
    household = weighted_entity_frame({"household_weight": [1.0, 2.0], **values})
    return SimpleNamespace(
        output_dataset=SimpleNamespace(
            data=SimpleNamespace(household=household, person=person)
        )
    )


def _weighted_change(before, after, variable: str) -> float:
    households = [side.output_dataset.data.household for side in (before, after)]
    return float((households[1][variable] - households[0][variable]).sum())


@pytest.mark.parametrize(
    "reform",
    [
        {"gov.hmrc.child_benefit.amount.eldest": 40.0},
        {"gov.hmrc.isa.lifetime.bonus_rate": 0.5},
    ],
    ids=["child_benefit", "lifetime_isa_bonus"],
)
def test_uk_spending_is_the_models_gov_spending_without_an_uprating_reform(reform):
    # The lists can agree while a formula adds something beyond them, as
    # ``household_benefits`` does, so compare the totals themselves.
    before = _uk_model_simulation(None)
    after = _uk_model_simulation(reform)
    spent = _weighted_change(before, after, "gov_spending")
    assert spent > 0

    budget = build_budgetary_impact("uk", before, after)

    assert budget.benefit_spending_impact == pytest.approx(spent, abs=0.01)


@pytest.mark.parametrize("rate", ["all", "non_sp"])
def test_uk_headline_counts_what_a_benefit_uprating_reform_pays(rate):
    # household_benefits adds the uprating rates a reform sets to its benefits,
    # and gov_spending doesn't. A spending total without them would make a
    # benefit uprating reform free.
    before = _uk_model_simulation(None)
    after = _uk_model_simulation({f"gov.contrib.benefit_uprating.{rate}": 0.05})
    paid = _weighted_change(before, after, "household_benefits")
    assert paid > 0

    budget = build_budgetary_impact("uk", before, after)

    assert budget.benefit_spending_impact == pytest.approx(paid, abs=0.01)
    assert budget.budgetary_impact == pytest.approx(
        budget.tax_revenue_impact - paid, abs=0.01
    )


def test_uk_runs_request_the_government_accounts_and_others_nothing():
    uk_baseline = SimpleNamespace(extra_variables={"person": ["age"]})
    uk_reform = SimpleNamespace(extra_variables=None)
    us = SimpleNamespace(extra_variables={})

    configure_budget_total_variables("uk", uk_baseline, uk_reform)
    configure_budget_total_variables("UK", uk_baseline)
    configure_budget_total_variables("us", us)

    # Added once each, beside the extras a simulation already had.
    uk_extras = {
        "household": ["gov_tax", "other_public_spending_budget_change"],
        "person": ["lifetime_isa_bonus"],
    }
    assert uk_baseline.extra_variables == {
        "person": ["age", *uk_extras["person"]],
        "household": uk_extras["household"],
    }
    assert uk_reform.extra_variables == uk_extras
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
