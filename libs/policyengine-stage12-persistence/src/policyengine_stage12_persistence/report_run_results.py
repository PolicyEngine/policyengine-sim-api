"""A report run's economy output as rows of the Public API's result tables.

The output is the single-year economy result Stage 12's coordinator builds,
in the format API v1 and v3 read today. Each part with a lossless place in a
result table becomes rows: per-report parts keyed by the report run, with its
two simulation runs where the table names them, and poverty and inequality
keyed by each simulation run. The SPM receipts and data version are columns
of the report run itself, which its completion sets. A cliff impact is not
stored here: each simulation run has its own cliff result, which the
worker that calculates it writes. ``result_inserts`` inserts the rows in
the transaction that completes the report run.

The result tables' models are the simulation service library's
(``policyengine_simulation_persistence.result_tables``), which the CI
comparison checks against the Public API's tables.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final, Literal, NamedTuple
from uuid import uuid4

from policyengine_simulation_contract.macro_output import (
    SingleYearMacroOutput,
    budget_total_variables,
)
from policyengine_simulation_persistence.result_tables import (
    BudgetSummary,
    CongressionalDistrictImpact,
    ConstituencyImpact,
    DecileImpact,
    Inequality,
    IntraDecileImpact,
    LaborSupplyDecileResponse,
    LaborSupplyResponse,
    LocalAuthorityImpact,
    Poverty,
    ProgramStatistics,
    WithheldAreaCode,
)
from sqlalchemy import insert
from sqlalchemy.dialects.postgresql import insert as postgresql_insert

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from policyengine_simulation_contract.macro_output import (
        AgePovertyOutput,
        BaselineReformValue,
        CongressionalDistrictImpactRecord,
        ConstituencyImpactRecord,
        DecileOutput,
        GenderPovertyOutput,
        GeographicImpactOutput,
        IntraDecileOutput,
        LocalAuthorityImpactRecord,
        RacePovertyOutput,
    )
    from policyengine_simulation_contract.stage12_execution import ReportRunIds
    from policyengine_simulation_persistence.orm_base import ResultBase
    from sqlalchemy.orm import Session

# The household variable each headline budget figure totals, and the column
# its figure goes in. ``budgetary_impact`` is tax minus benefits, as the
# economy output computes it, so it needs no row of its own. The tax and
# benefit rows take the country's ``budget_total_variables`` names, which
# replace the names here where they differ: the UK's are ``gov_tax`` and
# ``gov_spending``, and the US tax row is
# ``household_tax_and_federal_employer_payroll_tax``, which totals
# ``household_tax`` and the federal employer Social Security, Medicare and
# unemployment taxes.
BUDGET_FIGURES = (
    ("tax_revenue_impact", "household_tax", "change"),
    ("benefit_spending_impact", "household_benefits", "change"),
    ("state_tax_revenue_impact", "household_state_income_tax", "change"),
    ("baseline_net_income", "household_net_income", "baseline_total"),
    ("households", "household_weight", "baseline_total"),
)
# .py's poverty types behind the output's "poverty" and "deep_poverty".
POVERTY_TYPES = {
    "us": {"poverty": "spm", "deep_poverty": "spm_deep"},
    "uk": {"poverty": "relative_bhc", "deep_poverty": "absolute_bhc"},
}
# .py's poverty groups (``policyengine.outputs.poverty``), by the variable
# that selects them, named as the output's parts name them.
POVERTY_GROUPS = {
    "age": ("child", "adult", "senior"),
    "is_male": ("male", "female"),
    "race": ("white", "black", "hispanic", "other"),
}
# The variable .py groups UK wealth deciles' household net income by.
WEALTH_DECILE_VARIABLE = "household_wealth_decile"
INEQUALITY_INCOME_VARIABLES = {
    "us": "household_net_income",
    "uk": "equiv_hbai_household_net_income",
}
INTRA_DECILE_COLUMNS = {
    "Lose more than 5%": "lose_more_than_5pct",
    "Lose less than 5%": "lose_less_than_5pct",
    "No change": "no_change",
    "Gain less than 5%": "gain_less_than_5pct",
    "Gain more than 5%": "gain_more_than_5pct",
}
DISCLOSURE_FIELDS = (
    "disclosure_tier",
    "average_household_income_change_lower",
    "average_household_income_change_upper",
    "relative_household_income_change_lower",
    "relative_household_income_change_upper",
)


@dataclass(frozen=True)
class DistrictCodes:
    """US states' FIPS codes, and the states with one at-large district.

    Today's output names a district as ``"ST-NN"``, numbering an at-large
    district ``01``. Its row stores the Census GEOID parts instead: the
    state's FIPS code, and the district number, ``0`` for an at-large state.
    """

    state_fips: Mapping[str, int]
    at_large_states: frozenset[str]


@dataclass(frozen=True)
class ResultRows:
    """The rows one result table receives, and that table's mapped class.

    Rows ``shared_by_reports`` belong to a simulation run, which other report
    runs may share; a row such a run already holds is kept as stored.
    """

    model: type[ResultBase]
    rows: tuple[dict[str, Any], ...]
    shared_by_reports: bool


@dataclass(frozen=True)
class ReportRunResult:
    """Everything a report run's economy output is stored as.

    ``report_run_columns`` are the report run's own result columns, which
    its completion sets; ``rows`` go in the result tables.
    """

    report_run_columns: Mapping[str, Any]
    rows: tuple[ResultRows, ...]


def report_run_result(
    output: Mapping[str, Any],
    *,
    run_ids: ReportRunIds,
    country: str,
    district_codes: DistrictCodes | None = None,
) -> ReportRunResult:
    """Validate a single-year economy output and return what it is stored as.

    That is the report run's own result columns and the result tables' rows.
    Raises ValueError for an output that is not a single-year economy result,
    a country without poverty types, or a congressional district whose state
    ``district_codes`` doesn't name.
    """
    economy = SingleYearMacroOutput.model_validate(output)
    if country not in POVERTY_TYPES:
        msg = f"no poverty types are known for country {country!r}"
        raise ValueError(msg)
    report_keys = {
        "report_run_id": run_ids.report_run_id,
        "baseline_simulation_run_id": run_ids.baseline_simulation_run_id,
        "reform_simulation_run_id": run_ids.reform_simulation_run_id,
    }
    report_run_key = {"report_run_id": run_ids.report_run_id}
    return ReportRunResult(
        report_run_columns=_report_run_columns(economy),
        rows=(
            ResultRows(
                LaborSupplyResponse,
                _labor_supply_rows(economy, report_run_key),
                shared_by_reports=False,
            ),
            ResultRows(
                LaborSupplyDecileResponse,
                _labor_supply_decile_rows(economy, report_run_key),
                shared_by_reports=False,
            ),
            ResultRows(
                BudgetSummary,
                _budget_rows(economy, report_keys, country),
                shared_by_reports=False,
            ),
            ResultRows(
                DecileImpact,
                _decile_rows(economy, report_keys),
                shared_by_reports=False,
            ),
            ResultRows(
                IntraDecileImpact,
                _intra_decile_rows(economy, report_keys),
                shared_by_reports=False,
            ),
            ResultRows(
                Poverty,
                _poverty_rows(economy, run_ids, country),
                shared_by_reports=True,
            ),
            ResultRows(
                Inequality,
                _inequality_rows(economy, run_ids, country),
                shared_by_reports=True,
            ),
            ResultRows(
                ProgramStatistics,
                _program_rows(economy, report_keys),
                shared_by_reports=False,
            ),
            ResultRows(
                CongressionalDistrictImpact,
                _district_rows(economy, report_keys, district_codes),
                shared_by_reports=False,
            ),
            ResultRows(
                ConstituencyImpact,
                _area_rows(economy.constituency_impact, report_keys, "constituency"),
                shared_by_reports=False,
            ),
            ResultRows(
                LocalAuthorityImpact,
                _area_rows(
                    economy.local_authority_impact, report_keys, "local_authority"
                ),
                shared_by_reports=False,
            ),
            ResultRows(
                WithheldAreaCode,
                _withheld_rows(economy, report_keys),
                shared_by_reports=False,
            ),
        ),
    )


def _report_run_columns(economy: SingleYearMacroOutput) -> dict[str, Any]:
    """Return the SPM receipts and data version, as report run columns.

    A cliff impact is each simulation run's own cliff result, not a column of
    the report run.
    """
    receipts = economy.spm_provenance
    return {
        "spm_provenance": (
            None if receipts is None else receipts.model_dump(mode="json")
        ),
        "data_version": economy.data_version,
    }


def _labor_supply_rows(
    economy: SingleYearMacroOutput, keys: Mapping[str, Any]
) -> tuple[dict[str, Any], ...]:
    """Return the labour supply response's one row, or none without a response."""
    response = economy.labor_supply_response
    if response is None:
        return ()
    hours = response.hours
    return (
        {
            "id": uuid4(),
            **keys,
            "income_effect_earnings_change": response.income_lsr,
            "substitution_effect_earnings_change": response.substitution_lsr,
            "total_earnings_change": response.total_change,
            "revenue_change": response.revenue_change,
            "relative_income_effect": response.relative_lsr.income,
            "relative_substitution_effect": response.relative_lsr.substitution,
            "baseline_weekly_hours": hours.baseline,
            "reform_weekly_hours": hours.reform,
            "weekly_hours_change": hours.change,
            "weekly_hours_income_effect": hours.income_effect,
            "weekly_hours_substitution_effect": hours.substitution_effect,
        },
    )


def _labor_supply_decile_rows(
    economy: SingleYearMacroOutput, keys: Mapping[str, Any]
) -> tuple[dict[str, Any], ...]:
    """Return one row per decile the labour supply response names.

    .py reports averages for every decile it groups households in, and
    relative responses only for deciles above zero, so a decile without one
    has a null value.
    """
    response = economy.labor_supply_response
    if response is None:
        return ()
    values = {
        "average_income_effect": response.decile.average.income,
        "average_substitution_effect": response.decile.average.substitution,
        "relative_income_effect": response.decile.relative.income,
        "relative_substitution_effect": response.decile.relative.substitution,
    }
    deciles = sorted({decile for by_decile in values.values() for decile in by_decile})
    return tuple(
        {
            "id": uuid4(),
            **keys,
            "decile": decile,
            **{column: by_decile.get(decile) for column, by_decile in values.items()},
        }
        for decile in deciles
    )


def _program_rows(
    economy: SingleYearMacroOutput, keys: Mapping[str, Any]
) -> tuple[dict[str, Any], ...]:
    # The output names no program's entity, so every program's is null.
    return tuple(
        {
            "id": uuid4(),
            **keys,
            "program_name": program_name,
            "entity": None,
            "is_tax": program.is_tax,
            "baseline_total": program.baseline,
            "reform_total": program.reform,
            "change": program.difference,
        }
        for program_name, program in economy.detailed_budget.root.items()
    )


def _district_rows(
    economy: SingleYearMacroOutput,
    keys: Mapping[str, Any],
    district_codes: DistrictCodes | None,
) -> tuple[dict[str, Any], ...]:
    if economy.congressional_district_impact is None:
        return ()
    districts = economy.congressional_district_impact.districts
    if districts and district_codes is None:
        msg = "congressional districts need the US states' FIPS codes"
        raise ValueError(msg)
    return tuple(
        _district_row(district, keys, district_codes)
        for district in districts
        if district_codes is not None
    )


def _district_row(
    district: CongressionalDistrictImpactRecord,
    keys: Mapping[str, Any],
    district_codes: DistrictCodes,
) -> dict[str, Any]:
    state, _, number = district.district.partition("-")
    if state not in district_codes.state_fips or not number.isdigit():
        msg = f"congressional district {district.district!r} names no known state"
        raise ValueError(msg)
    state_fips = district_codes.state_fips[state]
    district_number = 0 if state in district_codes.at_large_states else int(number)
    return {
        "id": uuid4(),
        **keys,
        "district_geoid": state_fips * 100 + district_number,
        "state_fips": state_fips,
        "district_number": district_number,
        "average_household_income_change": district.average_household_income_change,
        "relative_household_income_change": district.relative_household_income_change,
        "winner_percentage": district.winner_percentage,
        "loser_percentage": district.loser_percentage,
        "no_change_percentage": district.no_change_percentage,
        "population": district.population,
    }


def _area_rows(
    areas: GeographicImpactOutput | None,
    keys: Mapping[str, Any],
    kind: Literal["constituency", "local_authority"],
) -> tuple[dict[str, Any], ...]:
    if areas is None:
        return ()
    records: list[ConstituencyImpactRecord | LocalAuthorityImpactRecord] = areas.root
    return tuple(
        {
            "id": uuid4(),
            **keys,
            f"{kind}_code": getattr(record, f"{kind}_code"),
            f"{kind}_name": getattr(record, f"{kind}_name"),
            "average_household_income_change": record.average_household_income_change,
            "relative_household_income_change": (
                record.relative_household_income_change
            ),
            "population": record.population,
            **{field: getattr(record, field) for field in DISCLOSURE_FIELDS},
        }
        for record in records
    )


def _withheld_rows(
    economy: SingleYearMacroOutput, keys: Mapping[str, Any]
) -> tuple[dict[str, Any], ...]:
    """Return a row per area disclosure control withheld, for the levels it lists."""
    levels = (
        ("constituency", economy.constituency_withheld_codes),
        ("local_authority", economy.local_authority_withheld_codes),
    )
    return tuple(
        {"id": uuid4(), **keys, "area_type": area_type, "code": code}
        for area_type, codes in levels
        for code in codes or ()
    )


def _budget_rows(
    economy: SingleYearMacroOutput, keys: Mapping[str, Any], country: str
) -> tuple[dict[str, Any], ...]:
    """Return the headline budget figures; state income tax only for the US.

    Each row names the variable its figure totals, so a UK report's tax and
    benefit rows are ``gov_tax`` and ``gov_spending``. A US report's tax row
    is ``household_tax_and_federal_employer_payroll_tax``, the total of
    ``household_tax`` and the federal employer payroll taxes, which no single
    variable holds; its entity stays ``household``. Today's output reports
    0.0 state income tax for a country without it, so a reader without that
    row reports 0.0 again.
    """
    tax_variable, benefit_variable = budget_total_variables(country)
    variables = {
        "tax_revenue_impact": tax_variable,
        "benefit_spending_impact": benefit_variable,
    }
    return tuple(
        {
            "id": uuid4(),
            **keys,
            "variable_name": variables.get(figure, variable),
            "entity": "household",
            column: getattr(economy.budget, figure),
        }
        for figure, variable, column in BUDGET_FIGURES
        if variable != "household_state_income_tax" or country == "us"
    )


def _decile_rows(
    economy: SingleYearMacroOutput, keys: Mapping[str, Any]
) -> tuple[dict[str, Any], ...]:
    rows = _decile_type_rows(economy.decile, None, keys)
    if economy.wealth_decile is not None:
        rows += _decile_type_rows(economy.wealth_decile, WEALTH_DECILE_VARIABLE, keys)
    return rows


def _decile_type_rows(
    deciles: DecileOutput, decile_variable: str | None, keys: Mapping[str, Any]
) -> tuple[dict[str, Any], ...]:
    """Return the change in household net income in each decile.

    Income deciles rank households by that income, so they name no separate
    ``decile_variable``; wealth deciles name the variable that ranks them.
    """
    return tuple(
        {
            "id": uuid4(),
            **keys,
            "income_variable": "household_net_income",
            "decile_variable": decile_variable,
            "entity": "household",
            "decile": int(decile),
            "quantiles": 10,
            "absolute_change": average,
            # .py's rows hold a percentage; today's output, a fraction.
            "relative_change": deciles.relative[decile] * 100,
        }
        for decile, average in deciles.average.items()
    )


def _intra_decile_rows(
    economy: SingleYearMacroOutput, keys: Mapping[str, Any]
) -> tuple[dict[str, Any], ...]:
    rows = _intra_decile_type_rows(economy.intra_decile, "income", keys)
    if economy.intra_wealth_decile is not None:
        rows += _intra_decile_type_rows(economy.intra_wealth_decile, "wealth", keys)
    return rows


def _intra_decile_type_rows(
    shares: IntraDecileOutput, decile_type: str, keys: Mapping[str, Any]
) -> tuple[dict[str, Any], ...]:
    """Return one row per decile, 1 to 10.

    Row 0 is .py's share across the whole population, which the output
    doesn't carry: its ``all`` is the mean of the decile shares, which a
    reader computes again from these rows.
    """
    decile_count = max((len(values) for values in shares.deciles.values()), default=0)
    return tuple(
        {
            "id": uuid4(),
            **keys,
            "decile_type": decile_type,
            "decile": index + 1,
            **{
                column: shares.deciles[label][index]
                for label, column in INTRA_DECILE_COLUMNS.items()
                if index < len(shares.deciles.get(label, ()))
            },
        }
        for index in range(decile_count)
    )


def _poverty_rows(
    economy: SingleYearMacroOutput, run_ids: ReportRunIds, country: str
) -> tuple[dict[str, Any], ...]:
    """Return each simulation run's poverty rates, for everyone and by group.

    As in .py's rows, ``filter_variable`` names the variable that selects a
    group and ``filter_group`` the group; both are null for everyone. Today's
    output reports 0.0 for a rate .py didn't report and for every rate of a
    breakdown it failed to calculate, so a stored 0.0 may be such a rate.
    """
    poverty_types = POVERTY_TYPES[country]
    return tuple(
        {
            "id": uuid4(),
            "simulation_run_id": simulation_run_id,
            "poverty_type": poverty_types[rate.measure],
            "entity": "person",
            "filter_variable": rate.filter_variable,
            "filter_group": rate.filter_group,
            "rate": getattr(rate.rates, side),
        }
        for side, simulation_run_id in _sides(run_ids)
        for rate in _poverty_rates(economy)
    )


class _PovertyRate(NamedTuple):
    """One measure's rates for everyone, or for the group a variable selects."""

    measure: str
    filter_variable: str | None
    filter_group: str | None
    rates: BaselineReformValue


def _poverty_rates(economy: SingleYearMacroOutput) -> list[_PovertyRate]:
    """Return each measure's rates for everyone and by group.

    Ages and genders have both measures; the output breaks only poverty, not
    deep poverty, down by race, and only in the US.
    """
    rates: list[_PovertyRate] = []
    for measure in ("poverty", "deep_poverty"):
        by_age = getattr(economy.poverty, measure)
        rates.append(_PovertyRate(measure, None, None, by_age.all))
        rates += _group_rates(measure, "age", by_age)
        rates += _group_rates(
            measure, "is_male", getattr(economy.poverty_by_gender, measure)
        )
    if economy.poverty_by_race is not None:
        rates += _group_rates("poverty", "race", economy.poverty_by_race.poverty)
    return rates


def _group_rates(
    measure: str,
    filter_variable: str,
    rates_by_group: AgePovertyOutput | GenderPovertyOutput | RacePovertyOutput,
) -> list[_PovertyRate]:
    return [
        _PovertyRate(measure, filter_variable, group, getattr(rates_by_group, group))
        for group in POVERTY_GROUPS[filter_variable]
    ]


def _inequality_rows(
    economy: SingleYearMacroOutput, run_ids: ReportRunIds, country: str
) -> tuple[dict[str, Any], ...]:
    return tuple(
        {
            "id": uuid4(),
            "simulation_run_id": simulation_run_id,
            "income_variable": INEQUALITY_INCOME_VARIABLES[country],
            "entity": "household",
            "gini": getattr(economy.inequality.gini, side),
            "top_10_share": getattr(economy.inequality.top_10_pct_share, side),
            "top_1_share": getattr(economy.inequality.top_1_pct_share, side),
        }
        for side, simulation_run_id in _sides(run_ids)
    )


def _sides(run_ids: ReportRunIds) -> tuple[tuple[str, Any], ...]:
    """Return each side whose simulation run's own rows the result stores.

    A report run naming one simulation run on both sides compares that run's
    output with itself, so the run's rows are stored once, from the baseline.
    """
    if run_ids.names_one_simulation_run:
        return (("baseline", run_ids.baseline_simulation_run_id),)
    return (
        ("baseline", run_ids.baseline_simulation_run_id),
        ("reform", run_ids.reform_simulation_run_id),
    )


# A bulk insert otherwise leaves out each column a row sets to None. Every row
# names the same columns, so the insert stays one statement that sets them NULL.
_EVERY_NAMED_COLUMN: Final = {"render_nulls": True}


def result_inserts(result: ReportRunResult) -> Callable[[Session], None]:
    """Return the step that inserts ``result``'s rows in an open transaction."""

    def insert_rows(session: Session) -> None:
        for result_rows in result.rows:
            if not result_rows.rows:
                continue
            statement = (
                postgresql_insert(result_rows.model).on_conflict_do_nothing()
                if result_rows.shared_by_reports
                else insert(result_rows.model)
            )
            session.execute(
                statement,
                _uniform_rows(result_rows.rows),
                execution_options=_EVERY_NAMED_COLUMN,
            )

    return insert_rows


def _uniform_rows(rows: tuple[dict[str, Any], ...]) -> list[dict[str, Any]]:
    """Give every row the same columns, unset ones null, for one batched insert."""
    columns = {name for row in rows for name in row}
    return [dict.fromkeys(columns) | row for row in rows]
