"""Find or create a report and its simulations by key, without a run (D4 · 0).

API v1's one-time migration creates each saved report's report with no
run: app v3 starts its first run when someone opens it. The create finds or
inserts each side's simulations and the report by their keys, as a create
with a run does (``keyed_economy_records``, ``keyed_window_records``,
``keyed_household_records``), and inserts no run of any kind, so a later
create with a run finds the same rows. These run against a database API
v1's own v2 migration chain built (``PUBLIC_API_SCHEMA_DATABASE_URL``), as
the simulation service's role, in a transaction rolled back afterwards.
"""

from __future__ import annotations

from typing import TYPE_CHECKING
from uuid import UUID, uuid4

import pytest
from conftest import (
    act_as_the_service,
    economy_store_on,
    in_session,
    rolled_back_transaction,
    session_factory_on,
)
from economy_rows import (
    CURRENT_LAW,
    VERSIONS,
    EconomyCatalog,
    insert_economy_catalog,
)
from policyengine_simulation_persistence import (
    KEY_VERSION,
    EconomyReportDefinition,
    FoundBudgetWindowWithoutRun,
    FoundReportWithoutRun,
    HouseholdReportDefinition,
    HouseholdReportStore,
    KeyedBudgetWindow,
    KeyedBudgetWindowWithoutRun,
    KeyedEconomyReport,
    KeyedEconomyReportWithoutRun,
    KeyedHouseholdReport,
    KeyedHouseholdReportWithoutRun,
    KeyedWindowYear,
    ProposedSide,
    SimulationChoice,
    WindowYearSimulations,
    find_or_create_budget_window,
    find_or_create_budget_window_without_run,
    find_or_create_economy_report,
    find_or_create_economy_report_without_run,
    find_or_create_household_report,
    find_or_create_household_report_without_run,
)
from public_api_rows import insert_household, insert_policy
from sqlalchemy import text

if TYPE_CHECKING:
    from sqlalchemy import Connection

pytestmark = pytest.mark.public_api_schema

FIRST_YEAR = 2026
WINDOW_YEARS = (2026, 2027, 2028)
STATEMENT_TIMEOUT_MILLISECONDS = 5_000
RUN_TABLES = ("simulation_runs", "report_runs", "budget_window_runs")
HOUSEHOLD_DOCUMENT = {
    "people": [
        {
            "id": "you",
            "values": {"age": 40},
            "memberships": {"household": "your household"},
        }
    ],
    "household": [{"id": "your household", "values": {}}],
}


def _report_definition(
    economy: EconomyCatalog, reform: SimulationChoice, *, window_size: int | None
) -> EconomyReportDefinition:
    return EconomyReportDefinition(
        country=economy.catalog.country,
        baseline=CURRENT_LAW,
        reform=reform,
        dataset_name="populace_us_2024",
        region_code="us",
        year=FIRST_YEAR,
        budget_window_size=window_size,
        spm=None,
    )


def _proposed_side() -> ProposedSide:
    return ProposedSide(simulation_id=uuid4(), simulation_run_id=uuid4())


def _economy_report(
    economy: EconomyCatalog, reform: SimulationChoice
) -> KeyedEconomyReport:
    """Return a request's economy report with its run, with fresh IDs to propose."""
    return KeyedEconomyReport(
        definition=_report_definition(economy, reform, window_size=None),
        report_id=uuid4(),
        run_id=uuid4(),
        baseline=_proposed_side(),
        reform=_proposed_side(),
        tax_benefit_model_id=economy.catalog.model_id,
        population=economy.population(),
        versions=VERSIONS,
        inputs={},
    )


def _budget_window(
    economy: EconomyCatalog, reform: SimulationChoice
) -> KeyedBudgetWindow:
    """Return a request's three-year window with its run, with fresh IDs."""
    return KeyedBudgetWindow(
        definition=_report_definition(economy, reform, window_size=len(WINDOW_YEARS)),
        report_id=uuid4(),
        window_run_id=uuid4(),
        tax_benefit_model_id=economy.catalog.model_id,
        population=economy.population(),
        versions=VERSIONS,
        inputs={},
        years=tuple(
            KeyedWindowYear(
                year=year,
                report_run_id=uuid4(),
                baseline=_proposed_side(),
                reform=_proposed_side(),
            )
            for year in WINDOW_YEARS
        ),
    )


def _household_report(
    economy: EconomyCatalog, household_id: UUID, reform: SimulationChoice | None
) -> KeyedHouseholdReport:
    """Return a request's household report with its run, with fresh IDs."""
    return KeyedHouseholdReport(
        definition=HouseholdReportDefinition(
            country="us",
            baseline=CURRENT_LAW,
            reform=reform,
            household_id=household_id,
            year=FIRST_YEAR,
        ),
        report_id=uuid4(),
        run_id=uuid4(),
        baseline=_proposed_side(),
        reform=None if reform is None else _proposed_side(),
        tax_benefit_model_id=economy.catalog.model_id,
        tax_benefit_model_version_id=economy.catalog.version_id,
        versions=VERSIONS,
    )


def _reform(connection: Connection, economy: EconomyCatalog) -> SimulationChoice:
    return SimulationChoice(
        policy_id=insert_policy(connection, economy.catalog), dynamic_id=None
    )


def _household(connection: Connection) -> UUID:
    return insert_household(
        connection, country="us", default_year=FIRST_YEAR, document=HOUSEHOLD_DOCUMENT
    )


def _row(connection: Connection, table_name: str, row_id: UUID) -> dict:
    row = connection.execute(
        text(f"SELECT * FROM public.{table_name} WHERE id = :id"),  # noqa: S608  # fixed table names
        {"id": row_id},
    ).mappings()
    return dict(row.one())


def _count(connection: Connection, table_name: str) -> int:
    return connection.execute(
        text(f"SELECT count(*) FROM public.{table_name}")  # noqa: S608  # fixed table names
    ).scalar_one()


def _run_counts(connection: Connection) -> dict[str, int]:
    return {name: _count(connection, name) for name in RUN_TABLES}


def _record_counts(connection: Connection) -> dict[str, int]:
    return {name: _count(connection, name) for name in ("simulations", "reports")}


def test_an_economy_report_without_a_run_is_created_with_its_simulations_only(
    public_api_database_url,
) -> None:
    with rolled_back_transaction(public_api_database_url) as connection:
        economy = insert_economy_catalog(connection)
        request = _economy_report(economy, _reform(connection, economy)).without_run
        act_as_the_service(connection)
        runs_before = _run_counts(connection)

        found = in_session(
            connection, find_or_create_economy_report_without_run, request
        )
        report = _row(connection, "reports", found.report_id)
        reform_simulation = _row(connection, "simulations", found.reform_simulation_id)
        runs_after = _run_counts(connection)

    assert isinstance(request, KeyedEconomyReportWithoutRun)
    assert found == FoundReportWithoutRun(
        report_id=request.report_id,
        report_inserted=True,
        baseline_simulation_id=request.baseline_simulation_id,
        reform_simulation_id=request.reform_simulation_id,
    )
    assert (report["key_version"], report["definition_key"]) == (
        KEY_VERSION,
        request.definition.definition_key,
    )
    assert report["baseline_simulation_id"] == request.baseline_simulation_id
    assert reform_simulation["definition_key"] == (
        request.definition.simulation("reform").definition_key
    )
    assert runs_after == runs_before


def test_an_economy_report_without_a_run_finds_the_report_a_create_with_one_made(
    public_api_database_url,
) -> None:
    with rolled_back_transaction(public_api_database_url) as connection:
        economy = insert_economy_catalog(connection)
        reform = _reform(connection, economy)
        act_as_the_service(connection)
        created = in_session(
            connection, find_or_create_economy_report, _economy_report(economy, reform)
        )
        counts = (_record_counts(connection), _run_counts(connection))

        found = in_session(
            connection,
            find_or_create_economy_report_without_run,
            _economy_report(economy, reform).without_run,
        )
        counts_again = (_record_counts(connection), _run_counts(connection))

    assert found == FoundReportWithoutRun(
        report_id=created.report_id,
        report_inserted=False,
        baseline_simulation_id=created.baseline.simulation_id,
        reform_simulation_id=created.reform.simulation_id,
    )
    assert counts_again == counts


def test_a_create_with_a_run_finds_the_economy_report_created_without_one(
    public_api_database_url,
) -> None:
    with rolled_back_transaction(public_api_database_url) as connection:
        economy = insert_economy_catalog(connection)
        reform = _reform(connection, economy)
        act_as_the_service(connection)
        without_run = in_session(
            connection,
            find_or_create_economy_report_without_run,
            _economy_report(economy, reform).without_run,
        )

        created = in_session(
            connection, find_or_create_economy_report, _economy_report(economy, reform)
        )

    assert (created.report_id, created.report_inserted) == (
        without_run.report_id,
        False,
    )
    assert created.run.inserted is True
    assert (created.baseline.simulation_id, created.reform.simulation_id) == (
        without_run.baseline_simulation_id,
        without_run.reform_simulation_id,
    )


def test_a_budget_window_without_a_run_is_created_with_each_years_simulations_only(
    public_api_database_url,
) -> None:
    with rolled_back_transaction(public_api_database_url) as connection:
        economy = insert_economy_catalog(connection)
        request = _budget_window(economy, _reform(connection, economy)).without_run
        act_as_the_service(connection)
        runs_before = _run_counts(connection)

        found = in_session(
            connection, find_or_create_budget_window_without_run, request
        )
        report = _row(connection, "reports", found.report_id)
        year_simulations = [
            _row(connection, "simulations", year.reform_simulation_id)
            for year in found.years
        ]
        runs_after = _run_counts(connection)

    assert isinstance(request, KeyedBudgetWindowWithoutRun)
    assert found == FoundBudgetWindowWithoutRun(
        report_id=request.report_id, report_inserted=True, years=request.years
    )
    assert [year.year for year in found.years] == list(WINDOW_YEARS)
    assert (report["budget_window_size"], report["definition_key"]) == (
        len(WINDOW_YEARS),
        request.definition.definition_key,
    )
    # The report names its first year's simulations.
    assert report["reform_simulation_id"] == found.years[0].reform_simulation_id
    for year, simulation in zip(found.years, year_simulations, strict=True):
        assert simulation["year"] == year.year
        assert simulation["definition_key"] == (
            request.definition.simulation("reform", year=year.year).definition_key
        )
    assert runs_after == runs_before


def test_a_budget_window_without_a_run_finds_the_window_a_create_with_one_made(
    public_api_database_url,
) -> None:
    with rolled_back_transaction(public_api_database_url) as connection:
        economy = insert_economy_catalog(connection)
        reform = _reform(connection, economy)
        act_as_the_service(connection)
        created = in_session(
            connection, find_or_create_budget_window, _budget_window(economy, reform)
        )
        counts = (_record_counts(connection), _run_counts(connection))

        found = in_session(
            connection,
            find_or_create_budget_window_without_run,
            _budget_window(economy, reform).without_run,
        )
        counts_again = (_record_counts(connection), _run_counts(connection))

    assert (found.report_id, found.report_inserted) == (created.report_id, False)
    assert found.years == tuple(
        WindowYearSimulations(
            year=year.year,
            baseline_simulation_id=year.baseline.simulation_id,
            reform_simulation_id=year.reform.simulation_id,
        )
        for year in created.years
    )
    assert counts_again == counts


def test_a_create_with_a_run_finds_the_budget_window_created_without_one(
    public_api_database_url,
) -> None:
    with rolled_back_transaction(public_api_database_url) as connection:
        economy = insert_economy_catalog(connection)
        reform = _reform(connection, economy)
        act_as_the_service(connection)
        without_run = in_session(
            connection,
            find_or_create_budget_window_without_run,
            _budget_window(economy, reform).without_run,
        )

        created = in_session(
            connection, find_or_create_budget_window, _budget_window(economy, reform)
        )

    assert (created.report_id, created.report_inserted) == (
        without_run.report_id,
        False,
    )
    assert created.window_run.inserted is True
    assert [year.reform.simulation_id for year in created.years] == [
        year.reform_simulation_id for year in without_run.years
    ]


@pytest.mark.parametrize("sides", ["baseline_and_reform", "baseline_alone"])
def test_a_household_report_without_a_run_is_created_with_its_simulations_only(
    public_api_database_url, sides: str
) -> None:
    with_reform = sides == "baseline_and_reform"
    with rolled_back_transaction(public_api_database_url) as connection:
        economy = insert_economy_catalog(connection)
        reform = _reform(connection, economy) if with_reform else None
        request = _household_report(economy, _household(connection), reform).without_run
        act_as_the_service(connection)
        runs_before = _run_counts(connection)

        found = in_session(
            connection, find_or_create_household_report_without_run, request
        )
        report = _row(connection, "reports", found.report_id)
        runs_after = _run_counts(connection)

    assert isinstance(request, KeyedHouseholdReportWithoutRun)
    assert found == FoundReportWithoutRun(
        report_id=request.report_id,
        report_inserted=True,
        baseline_simulation_id=request.baseline_simulation_id,
        reform_simulation_id=request.reform_simulation_id,
    )
    assert (found.reform_simulation_id is None) is (not with_reform)
    assert (report["household_id"], report["definition_key"]) == (
        request.definition.household_id,
        request.definition.definition_key,
    )
    assert report["reform_simulation_id"] == request.reform_simulation_id
    assert runs_after == runs_before


def test_a_household_report_without_a_run_finds_the_report_a_create_with_one_made(
    public_api_database_url,
) -> None:
    with rolled_back_transaction(public_api_database_url) as connection:
        economy = insert_economy_catalog(connection)
        reform = _reform(connection, economy)
        household_id = _household(connection)
        act_as_the_service(connection)
        created = in_session(
            connection,
            find_or_create_household_report,
            _household_report(economy, household_id, reform),
        )
        counts = (_record_counts(connection), _run_counts(connection))

        found = in_session(
            connection,
            find_or_create_household_report_without_run,
            _household_report(economy, household_id, reform).without_run,
        )
        counts_again = (_record_counts(connection), _run_counts(connection))

    assert created.reform is not None
    assert found == FoundReportWithoutRun(
        report_id=created.report_id,
        report_inserted=False,
        baseline_simulation_id=created.baseline.simulation_id,
        reform_simulation_id=created.reform.simulation_id,
    )
    assert counts_again == counts


def test_a_household_report_without_a_run_names_a_reform_side_with_a_reform() -> None:
    definition = HouseholdReportDefinition(
        country="us",
        baseline=CURRENT_LAW,
        reform=None,
        household_id=uuid4(),
        year=FIRST_YEAR,
    )

    with pytest.raises(ValueError, match="reform side exactly when it has one"):
        KeyedHouseholdReportWithoutRun(
            definition=definition,
            report_id=uuid4(),
            baseline_simulation_id=uuid4(),
            reform_simulation_id=uuid4(),
            tax_benefit_model_id=uuid4(),
            tax_benefit_model_version_id=uuid4(),
        )


def test_the_stores_create_reports_without_a_run_in_their_own_transactions(
    public_api_database_url,
) -> None:
    with rolled_back_transaction(public_api_database_url) as connection:
        economy = insert_economy_catalog(connection)
        reform = _reform(connection, economy)
        household_id = _household(connection)
        act_as_the_service(connection)
        economy_store = economy_store_on(connection)
        household_store = HouseholdReportStore.from_session_factory(
            session_factory_on(connection),
            statement_timeout_milliseconds=STATEMENT_TIMEOUT_MILLISECONDS,
        )
        runs_before = _run_counts(connection)

        report = economy_store.find_or_create_report_without_run(
            _economy_report(economy, reform).without_run
        )
        window = economy_store.find_or_create_budget_window_without_run(
            _budget_window(economy, reform).without_run
        )
        household_report = household_store.find_or_create_report_without_run(
            _household_report(economy, household_id, reform).without_run
        )
        stored_report_ids = {
            _row(connection, "reports", report_id)["id"]
            for report_id in (
                report.report_id,
                window.report_id,
                household_report.report_id,
            )
        }
        runs_after = _run_counts(connection)

    assert len(stored_report_ids) == 3
    assert runs_after == runs_before
