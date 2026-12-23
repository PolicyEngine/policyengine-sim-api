"""Budget output segment builders."""

from __future__ import annotations

import math
from typing import TYPE_CHECKING

from policyengine_simulation_contract.macro_output import budget_total_variables

from policyengine_simulation_executor.simulation_macro_output import (
    BudgetaryImpact,
    DetailedBudgetOutput,
    DetailedBudgetProgramOutput,
)
from policyengine_simulation_executor.simulation_output_common import (
    _change_output_variable,
    _collection_records,
    _count_output_entities,
    _number,
    _sum_output_variable,
)

if TYPE_CHECKING:
    from policyengine.core import Simulation

# Upper bounds on the published household count. Each is well above any real
# run and far below the sum of squared weights that #767 published (about 10^4
# times the count). The US has about 131 million households (US Census Bureau,
# Current Population Survey 2023) and the UK about 28 million (ONS, Families and
# households in the UK 2023).
MAX_PLAUSIBLE_HOUSEHOLDS = {"us": 2e8, "uk": 6e7}

# The terms a UK report's ``gov_spending`` row totals, with the entity each is
# on. policyengine-uk's ``gov_spending`` leaves out what the benefit uprating
# reforms pay (``gov.contrib.benefit_uprating``), which ``household_benefits``
# counts, so a benefit uprating reform would cost nothing. Until it counts them,
# this totals the same spending itself: the household benefits, plus the two
# terms ``gov_spending`` adds to them. A test checks that those are all it
# adds, so once ``gov_spending`` counts the uprating this is ``gov_spending``
# and can read it instead.
UK_SPENDING_TERMS = (
    ("household", "household_benefits"),
    ("person", "lifetime_isa_bonus"),
    ("household", "other_public_spending_budget_change"),
)

# The terms a US report's tax figure totals, with the entity each is on.
# ``household_tax`` counts employee payroll tax but no employer tax, so once
# policyengine-us passes an employer tax change on to wages, it would count
# the fall in income and employee tax without the employer tax that caused it.
# The federal employer payroll taxes are added to it; state and local employer
# taxes are not (``employer_payroll_tax`` adds them, so it isn't read). The
# person columns are in every US run's output because .py's
# ``_BUDGETARY_IMPACT_EXTRA_VARIABLES`` names them, which its
# ``configure_budgetary_impact_variables`` adds before the run calculates.
# The figure's stored row is named for the total
# (``budget_total_variables("us")``), since no variable holds it.
US_TAX_TERMS = (
    ("household", "household_tax"),
    ("person", "employer_social_security_tax"),
    ("person", "employer_medicare_tax"),
    ("person", "employer_federal_unemployment_tax"),
)


class ImplausibleEntityCountError(ValueError):
    """A published entity count is negative, not finite or above its bound."""


def build_detailed_budget(analysis: object) -> DetailedBudgetOutput:
    """Return per-program baseline, reform and difference totals from the analysis.

    Rows without a program name are skipped, and a missing or non-finite
    ``change`` falls back to reform minus baseline. Each program carries the
    analysis's ``is_tax`` flag, so consumers sign it without a list of their
    own; it is None when the row has no flag.
    """
    collection = getattr(analysis, "program_statistics", None)
    if isinstance(collection, DetailedBudgetOutput):
        return collection
    detailed_budget: dict[str, DetailedBudgetProgramOutput] = {}
    for row in _collection_records(collection):
        program_name = row.get("program_name")
        if not program_name:
            continue
        baseline = _number(row.get("baseline_total"))
        reform = _number(row.get("reform_total"))
        detailed_budget[str(program_name)] = DetailedBudgetProgramOutput(
            baseline=baseline,
            reform=reform,
            difference=_number(row.get("change"), reform - baseline),
            is_tax=_is_tax(row.get("is_tax")),
        )
    return DetailedBudgetOutput(detailed_budget)


def _is_tax(value: object) -> bool | None:
    """Return a row's ``is_tax`` flag as a bool, or None when the row has none."""
    item = getattr(value, "item", None)
    if callable(item):
        value = item()  # a numpy scalar
    return value if isinstance(value, bool) else None


def _require_plausible_households(country: str, households: float) -> None:
    """Refuse a household count no real run of the country could produce.

    A count is a plain sum of weights, so it is never negative, and one far
    above the country's population means the weights were aggregated as
    values. A country without a bound only needs a finite, non-negative count.
    """
    maximum = MAX_PLAUSIBLE_HOUSEHOLDS.get(country.lower(), math.inf)
    if not (math.isfinite(households) and 0 <= households <= maximum):
        msg = (
            f"{country.upper()} household count {households:,.0f} is outside the "
            f"plausible range 0 to {maximum:,.0f}; check that the household "
            "weights are summed plainly, not aggregated as values"
        )
        raise ImplausibleEntityCountError(msg)


def configure_budget_total_variables(country: str, *simulations: Simulation) -> None:
    """Add the UK's budget totals to each simulation's output variables.

    The US totals ``US_TAX_TERMS`` and ``household_benefits``: the household
    variables are policyengine's default outputs, and policyengine's own
    ``configure_budgetary_impact_variables`` adds the person columns. Other
    countries total ``household_tax`` and ``household_benefits``. The UK
    totals ``gov_tax`` and ``UK_SPENDING_TERMS``, of which only
    ``household_benefits`` is a default output. Call this before the
    simulations run (``ensure()``), as ``configure_budgetary_impact_variables``
    is called for the US.
    """
    if country.lower() != "uk":
        return
    from policyengine.outputs.extra_variables import (  # noqa: PLC0415  # policyengine stays out of this module's import-time imports
        add_extra_variables,
    )

    extras: dict[str, list[str]] = {"household": ["gov_tax"]}
    for entity, variable in UK_SPENDING_TERMS:
        if variable != "household_benefits":
            extras.setdefault(entity, []).append(variable)
    for simulation in simulations:
        add_extra_variables(simulation, extras)


def build_budgetary_impact(
    country: str, baseline: Simulation, reform: Simulation
) -> BudgetaryImpact:
    """Compute headline budget figures from the country's tax and benefit totals.

    For the US, ``tax_revenue_impact`` is the change in ``US_TAX_TERMS``:
    ``household_tax`` and the federal employer payroll taxes, summed over
    people; ``benefit_spending_impact`` is the change in
    ``household_benefits``. For the UK, they are the model's government
    accounts: ``gov_tax``, which counts employer National Insurance, and the
    government's spending (``UK_SPENDING_TERMS``). Other countries total the
    household variables ``budget_total_variables`` names. A column a
    simulation's output lacks is never taken as zero: it goes to
    policyengine's ``ChangeAggregate``, as for every other figure, which
    raises its error for a variable the run didn't output.
    ``budgetary_impact`` is the tax revenue change minus the benefit spending
    change. State income tax is only modelled for the US; elsewhere its
    impact is 0.0. A household count outside the country's plausible range
    raises ``ImplausibleEntityCountError``.
    """
    tax_variable, benefit_variable = budget_total_variables(country)
    if country.lower() == "us":
        tax_revenue_impact = sum(
            _change_output_variable(baseline, reform, variable, entity=entity)
            for entity, variable in US_TAX_TERMS
        )
    else:
        tax_revenue_impact = _change_output_variable(
            baseline, reform, tax_variable, entity="household"
        )
    if country.lower() == "uk":
        benefit_spending_impact = sum(
            _change_output_variable(baseline, reform, variable, entity=entity)
            for entity, variable in UK_SPENDING_TERMS
        )
    else:
        benefit_spending_impact = _change_output_variable(
            baseline, reform, benefit_variable, entity="household"
        )
    state_tax_revenue_impact = (
        _change_output_variable(
            baseline,
            reform,
            "household_state_income_tax",
            entity="household",
        )
        if country == "us"
        else 0.0
    )

    households = _count_output_entities(
        baseline, entity="household", weight="household_weight"
    )
    _require_plausible_households(country, households)

    return BudgetaryImpact(
        tax_revenue_impact=tax_revenue_impact,
        state_tax_revenue_impact=state_tax_revenue_impact,
        benefit_spending_impact=benefit_spending_impact,
        budgetary_impact=tax_revenue_impact - benefit_spending_impact,
        households=households,
        baseline_net_income=_sum_output_variable(
            baseline, "household_net_income", entity="household"
        ),
    )
