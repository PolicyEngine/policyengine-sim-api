"""Re-running a stored budget-window report on a later catalog version.

A budget window's re-run is a new budget-window run of the report, with a
report run per year. Each year's sides are the simulations that year's
report run of the report's newest window run names, which may belong to
another report when that year joined another report's run. These run
against a database the Public API's own v2 migration chain built
(``PUBLIC_API_SCHEMA_DATABASE_URL``), as the simulation service's role, in
a transaction rolled back afterwards.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

import pytest
from conftest import (
    act_as_the_service,
    economy_store_on,
    in_session,
    rolled_back_transaction,
)
from economy_rows import (
    CURRENT_LAW,
    LATER_POLICYENGINE_VERSION,
    LATER_VERSIONS,
    VERSIONS,
    EconomyCatalog,
    RunShape,
    StoredRun,
    insert_economy_catalog,
    insert_later_catalog,
    insert_report_of,
    insert_simulation_run,
)
from policyengine_simulation_persistence import (
    BudgetWindowRun,
    EconomyPopulation,
    EconomyRecordReferenceError,
    EconomyReportDefinition,
    EconomyRequest,
    FoundBudgetWindow,
    FoundBudgetWindowWithoutRun,
    KeyedBudgetWindow,
    KeyedBudgetWindowWithoutRun,
    KeyedWindowYear,
    NewWindowRerun,
    ProposedSide,
    ReportRun,
    ReportRunStatus,
    RerunRecordDeletedError,
    RerunSide,
    SimulationStatus,
    WindowRerunYear,
    WindowYearDefinition,
    find_or_create_budget_window,
    find_or_create_budget_window_without_run,
    insert_window_rerun,
    read_report_definition,
)
from sqlalchemy import event, insert, text

if TYPE_CHECKING:
    from sqlalchemy import Connection

pytestmark = pytest.mark.public_api_schema

WINDOW_YEARS = (2026, 2027, 2028)
LATER_REQUEST = EconomyRequest(
    country="us",
    policyengine_version=LATER_POLICYENGINE_VERSION,
    region_code="us",
    dataset_name="populace_us_2024",
    year=2026,
)


@dataclass(frozen=True)
class StoredWindowYear:
    """A year of a stored window: its report run and each side's simulation run."""

    year: int
    report_run_id: UUID
    baseline: StoredRun
    reform: StoredRun


@dataclass(frozen=True)
class StoredWindow:
    """A stored budget-window report, its window run and each year's rows."""

    report_id: UUID
    window_run_id: UUID
    years: tuple[StoredWindowYear, ...]


def _insert_window_rows(
    connection: Connection, economy: EconomyCatalog
) -> StoredWindow:
    """Insert a window with no key, as the service created one before keys.

    Its ``type`` is ``budget_window``, as API v1's revision rewrites such a
    window's. Each year has its own current-law simulations, with a pending
    run each; the report names its first year's; its window run and each
    year's report run are pending.
    """
    pending = RunShape(status=SimulationStatus.PENDING)
    years = tuple(
        StoredWindowYear(
            year=year,
            report_run_id=uuid4(),
            baseline=insert_simulation_run(
                connection, economy.population(year=year), pending
            ),
            reform=insert_simulation_run(
                connection, economy.population(year=year), pending
            ),
        )
        for year in WINDOW_YEARS
    )
    first_year = years[0]
    report_id = insert_report_of(
        connection,
        economy,
        (first_year.baseline, first_year.reform),
        budget_window_size=len(years),
        report_type="budget_window",
    )
    window_run_id = uuid4()
    connection.execute(
        insert(BudgetWindowRun).values(
            id=window_run_id,
            report_id=report_id,
            tax_benefit_model_version_id=economy.catalog.version_id,
            recalculate=False,
            status=ReportRunStatus.PENDING,
        )
    )
    connection.execute(
        insert(ReportRun),
        [
            {
                "id": window_year.report_run_id,
                "report_id": report_id,
                "baseline_simulation_run_id": window_year.baseline.simulation_run_id,
                "reform_simulation_run_id": window_year.reform.simulation_run_id,
                "budget_window_run_id": window_run_id,
                "year": window_year.year,
                "country_package_version": VERSIONS.country_package_version,
                "policyengine_version": VERSIONS.policyengine_version,
                "status": ReportRunStatus.PENDING,
                "modal_call_id": None,
                "forced": False,
            }
            for window_year in years
        ],
    )
    return StoredWindow(report_id=report_id, window_run_id=window_run_id, years=years)


def _stored_window(
    connection: Connection,
    economy: EconomyCatalog,
    *,
    window_status: ReportRunStatus = ReportRunStatus.SUCCEEDED,
) -> StoredWindow:
    """Insert a window as the service created one before keys, then end its runs."""
    report = _insert_window_rows(connection, economy)
    # Earlier than anything else the test's transaction creates, whose rows
    # all get the transaction's time.
    for table, condition in (
        ("budget_window_runs", "id = :window_run_id"),
        ("report_runs", "budget_window_run_id = :window_run_id"),
    ):
        connection.execute(
            text(
                f"UPDATE public.{table} "  # noqa: S608  # fixed table names
                f"SET created_at = created_at - interval '1 hour' WHERE {condition}"
            ),
            {"window_run_id": report.window_run_id},
        )
    if window_status is not ReportRunStatus.PENDING:
        ended = window_status in {ReportRunStatus.SUCCEEDED, ReportRunStatus.FAILED}
        for table, condition in (
            ("budget_window_runs", "id = :window_run_id"),
            ("report_runs", "budget_window_run_id = :window_run_id"),
            (
                "simulation_runs",
                "id IN (SELECT baseline_simulation_run_id FROM public.report_runs "
                "WHERE budget_window_run_id = :window_run_id UNION "
                "SELECT reform_simulation_run_id FROM public.report_runs "
                "WHERE budget_window_run_id = :window_run_id)",
            ),
        ):
            connection.execute(
                text(
                    f"UPDATE public.{table} SET status = :status, "  # noqa: S608  # fixed table names
                    "completed_at = CASE WHEN :ended THEN now() END "
                    f"WHERE {condition}"
                ),
                {
                    "status": window_status.value,
                    "ended": ended,
                    "window_run_id": report.window_run_id,
                },
            )
    return report


def _row(connection: Connection, table_name: str, row_id: UUID) -> dict:
    row = connection.execute(
        text(f"SELECT * FROM public.{table_name} WHERE id = :id"),  # noqa: S608  # fixed table names
        {"id": row_id},
    ).mappings()
    return dict(row.one())


def _window_rerun_of(
    stored: StoredWindow, later: EconomyCatalog, *, recalculate: bool = False
) -> NewWindowRerun:
    return NewWindowRerun(
        report_id=stored.report_id,
        window_run_id=uuid4(),
        population=later.population(year=WINDOW_YEARS[0]),
        versions=LATER_VERSIONS,
        recalculate=recalculate,
        years=tuple(
            WindowRerunYear(
                year=window_year.year,
                report_run_id=uuid4(),
                baseline=RerunSide(
                    simulation_id=window_year.baseline.simulation_id,
                    simulation_run_id=uuid4(),
                ),
                reform=RerunSide(
                    simulation_id=window_year.reform.simulation_id,
                    simulation_run_id=uuid4(),
                ),
            )
            for window_year in stored.years
        ),
    )


def test_a_budget_windows_definition_names_each_years_simulations(
    public_api_database_url,
) -> None:
    with rolled_back_transaction(public_api_database_url) as connection:
        economy = insert_economy_catalog(connection)
        stored = _stored_window(connection, economy)
        act_as_the_service(connection)

        definition = in_session(connection, read_report_definition, stored.report_id)

    assert definition is not None
    assert (definition.kind, definition.year, definition.budget_window_size) == (
        "budget_window",
        2026,
        3,
    )
    assert definition.window_years == tuple(
        WindowYearDefinition(
            year=window_year.year,
            baseline_simulation_id=window_year.baseline.simulation_id,
            reform_simulation_id=window_year.reform.simulation_id,
        )
        for window_year in stored.years
    )


def test_a_definitions_years_come_from_the_newest_window_run(
    public_api_database_url,
) -> None:
    """A year naming another report's simulation run names that simulation."""
    with rolled_back_transaction(public_api_database_url) as connection:
        economy = insert_economy_catalog(connection)
        later = insert_later_catalog(connection, economy)
        stored = _stored_window(connection, economy)
        other_2027 = _stored_window(connection, economy).years[1]
        rerun = _window_rerun_of(stored, later)
        years = list(rerun.years)
        years[1] = replace(
            years[1],
            baseline=RerunSide(
                simulation_id=other_2027.baseline.simulation_id,
                simulation_run_id=uuid4(),
            ),
        )
        act_as_the_service(connection)
        in_session(connection, insert_window_rerun, replace(rerun, years=tuple(years)))

        definition = in_session(connection, read_report_definition, stored.report_id)

    assert definition is not None
    assert [year.baseline_simulation_id for year in definition.window_years] == [
        stored.years[0].baseline.simulation_id,
        other_2027.baseline.simulation_id,
        stored.years[2].baseline.simulation_id,
    ]


def test_a_forced_window_rerun_creates_a_window_run_and_each_years_new_runs(
    public_api_database_url,
) -> None:
    """Answer 3: no run is reused or joined."""
    with rolled_back_transaction(public_api_database_url) as connection:
        economy = insert_economy_catalog(connection)
        later = insert_later_catalog(connection, economy)
        stored = _stored_window(connection, economy)
        rerun = _window_rerun_of(stored, later, recalculate=True)
        act_as_the_service(connection)

        found = in_session(connection, insert_window_rerun, rerun)
        window_run = _row(connection, "budget_window_runs", rerun.window_run_id)
        year_runs = [
            _row(connection, "report_runs", year.report_run_id) for year in rerun.years
        ]
        reform_run_2028 = _row(
            connection, "simulation_runs", rerun.years[2].reform.simulation_run_id
        )
        earlier_window = _row(connection, "budget_window_runs", stored.window_run_id)

    assert {
        key: window_run[key]
        for key in (
            "report_id",
            "tax_benefit_model_version_id",
            "policyengine_version",
            "recalculate",
            "status",
        )
    } == {
        "report_id": stored.report_id,
        "tax_benefit_model_version_id": later.catalog.version_id,
        "policyengine_version": LATER_POLICYENGINE_VERSION,
        "recalculate": True,
        "status": ReportRunStatus.PENDING,
    }
    assert (found.window_run.id, found.window_run.inserted) == (
        rerun.window_run_id,
        True,
    )
    assert all(year.baseline.run_inserted for year in found.years)
    assert [
        (
            run["year"],
            run["budget_window_run_id"],
            run["status"],
            run["policyengine_version"],
        )
        for run in year_runs
    ] == [
        (
            year,
            rerun.window_run_id,
            ReportRunStatus.PENDING,
            LATER_POLICYENGINE_VERSION,
        )
        for year in WINDOW_YEARS
    ]
    assert year_runs[1]["baseline_simulation_run_id"] == (
        rerun.years[1].baseline.simulation_run_id
    )
    assert (
        reform_run_2028["simulation_id"],
        reform_run_2028["year"],
        reform_run_2028["tax_benefit_model_version_id"],
        reform_run_2028["status"],
    ) == (
        stored.years[2].reform.simulation_id,
        2028,
        later.catalog.version_id,
        SimulationStatus.PENDING,
    )
    assert earlier_window["status"] == ReportRunStatus.SUCCEEDED


def _keyed_window(connection: Connection, economy: EconomyCatalog) -> FoundBudgetWindow:
    """Create a keyed window of current law against current law, as the service."""
    definition = EconomyReportDefinition(
        country="us",
        baseline=CURRENT_LAW,
        reform=CURRENT_LAW,
        dataset_name="populace_us_2024",
        region_code="us",
        year=WINDOW_YEARS[0],
        budget_window_size=len(WINDOW_YEARS),
        spm=None,
    )
    return in_session(
        connection,
        find_or_create_budget_window,
        KeyedBudgetWindow(
            definition=definition,
            report_id=uuid4(),
            window_run_id=uuid4(),
            tax_benefit_model_id=economy.catalog.model_id,
            population=economy.population(year=WINDOW_YEARS[0]),
            versions=VERSIONS,
            inputs={},
            years=tuple(
                KeyedWindowYear(
                    year=year,
                    report_run_id=uuid4(),
                    baseline=ProposedSide(
                        simulation_id=uuid4(), simulation_run_id=uuid4()
                    ),
                    reform=ProposedSide(
                        simulation_id=uuid4(), simulation_run_id=uuid4()
                    ),
                )
                for year in WINDOW_YEARS
            ),
        ),
    )


def _rerun_of_keyed(
    found: FoundBudgetWindow, economy: EconomyCatalog
) -> NewWindowRerun:
    """Return an unforced re-run of a keyed window on its own versions."""
    return NewWindowRerun(
        report_id=found.report_id,
        window_run_id=uuid4(),
        population=economy.population(year=WINDOW_YEARS[0]),
        versions=VERSIONS,
        recalculate=False,
        years=tuple(
            WindowRerunYear(
                year=year.year,
                report_run_id=uuid4(),
                baseline=RerunSide(
                    simulation_id=year.baseline.simulation_id,
                    simulation_run_id=uuid4(),
                ),
                reform=RerunSide(
                    simulation_id=year.reform.simulation_id,
                    simulation_run_id=uuid4(),
                ),
            )
            for year in found.years
        ),
    )


def test_an_unforced_window_rerun_joins_a_keyed_windows_run_on_its_versions(
    public_api_database_url,
) -> None:
    """Answers 3 and 8: the window run under way is joined, with its year runs."""
    with rolled_back_transaction(public_api_database_url) as connection:
        economy = insert_economy_catalog(connection)
        act_as_the_service(connection)
        found = _keyed_window(connection, economy)

        joined = in_session(
            connection, insert_window_rerun, _rerun_of_keyed(found, economy)
        )

    assert (joined.window_run.id, joined.window_run.inserted) == (
        found.window_run.id,
        False,
    )
    assert [year.report_run_id for year in joined.years] == [
        year.report_run_id for year in found.years
    ]


def test_an_unforced_window_rerun_after_a_failed_run_names_its_years_runs(
    public_api_database_url,
) -> None:
    """Each year's sides join their simulations' runs under a new window run."""
    with rolled_back_transaction(public_api_database_url) as connection:
        economy = insert_economy_catalog(connection)
        act_as_the_service(connection)
        found = _keyed_window(connection, economy)
        connection.execute(text("RESET ROLE"))
        connection.execute(
            text(
                "UPDATE public.budget_window_runs SET status = 'failed', "
                "completed_at = now() WHERE id = :id"
            ),
            {"id": found.window_run.id},
        )
        act_as_the_service(connection)
        rerun = _rerun_of_keyed(found, economy)

        created = in_session(connection, insert_window_rerun, rerun)
        window_run = _row(connection, "budget_window_runs", rerun.window_run_id)

    assert (created.window_run.id, created.window_run.inserted) == (
        rerun.window_run_id,
        True,
    )
    assert window_run["recalculate"] is False
    for first, again in zip(found.years, created.years, strict=True):
        assert again.baseline.simulation_run_id == first.baseline.simulation_run_id
        assert again.baseline.run_inserted is False


def test_a_window_reruns_inputs_are_read_on_the_current_catalog_version(
    public_api_database_url,
) -> None:
    with rolled_back_transaction(public_api_database_url) as connection:
        economy = insert_economy_catalog(connection)
        later = insert_later_catalog(connection, economy)
        _stored_window(connection, economy)
        act_as_the_service(connection)

        inputs = economy_store_on(connection).read_window_rerun_inputs(
            LATER_REQUEST, baseline=CURRENT_LAW, reform=CURRENT_LAW
        )

    assert (inputs.catalog.catalog_version_id, inputs.catalog.region.id) == (
        later.catalog.version_id,
        later.region_id,
    )
    assert inputs.catalog.dataset.id == later.dataset_id
    assert (inputs.baseline.choice, inputs.reform.choice) == (CURRENT_LAW, CURRENT_LAW)


def test_a_window_rerun_is_created_through_the_store(public_api_database_url) -> None:
    with rolled_back_transaction(public_api_database_url) as connection:
        economy = insert_economy_catalog(connection)
        later = insert_later_catalog(connection, economy)
        stored = _stored_window(connection, economy)
        rerun = _window_rerun_of(stored, later)
        act_as_the_service(connection)
        store = economy_store_on(connection)

        created = store.create_window_rerun(rerun)
        joined = store.create_window_rerun(_window_rerun_of(stored, later))

        assert _row(connection, "budget_window_runs", rerun.window_run_id)[
            "policyengine_version"
        ] == (LATER_POLICYENGINE_VERSION)
    assert (created.window_run.inserted, joined.window_run.inserted) == (True, False)
    assert joined.window_run.id == rerun.window_run_id


def test_a_window_rerun_refuses_years_that_are_not_its_window() -> None:
    """Its years run one at a time from its first year, at most 75 of them."""
    year = WindowRerunYear(
        year=2026,
        report_run_id=uuid4(),
        baseline=RerunSide(simulation_id=uuid4(), simulation_run_id=uuid4()),
        reform=RerunSide(simulation_id=uuid4(), simulation_run_id=uuid4()),
    )
    rerun = NewWindowRerun(
        report_id=uuid4(),
        window_run_id=uuid4(),
        population=EconomyPopulation(
            tax_benefit_model_version_id=uuid4(),
            region_id=uuid4(),
            dataset_id=uuid4(),
            year=2026,
        ),
        versions=LATER_VERSIONS,
        recalculate=False,
        years=(year,),
    )

    for years in (
        (),
        (replace(year, year=2027),),
        (year, replace(year, year=2028)),
        tuple(replace(year, year=2026 + offset) for offset in range(76)),
    ):
        with pytest.raises(ValueError, match="consecutive years"):
            replace(rerun, years=years)


def test_a_year_naming_no_reform_is_left_out_of_a_windows_definition(
    public_api_database_url,
) -> None:
    with rolled_back_transaction(public_api_database_url) as connection:
        economy = insert_economy_catalog(connection)
        stored = _stored_window(connection, economy)
        connection.execute(
            text(
                "UPDATE public.report_runs SET reform_simulation_run_id = NULL "
                "WHERE id = :id"
            ),
            {"id": stored.years[1].report_run_id},
        )
        act_as_the_service(connection)

        definition = in_session(connection, read_report_definition, stored.report_id)

    assert definition is not None
    assert [year.year for year in definition.window_years] == [2026, 2028]


def test_a_window_rerun_of_a_deleted_report_or_year_simulation_is_refused(
    public_api_database_url,
) -> None:
    with rolled_back_transaction(public_api_database_url) as connection:
        economy = insert_economy_catalog(connection)
        later = insert_later_catalog(connection, economy)
        stored = _stored_window(connection, economy)
        act_as_the_service(connection)
        rerun = _window_rerun_of(stored, later)
        gone_year = replace(
            rerun.years[2],
            reform=RerunSide(simulation_id=uuid4(), simulation_run_id=uuid4()),
        )

        with pytest.raises(RerunRecordDeletedError), connection.begin_nested():
            in_session(
                connection, insert_window_rerun, replace(rerun, report_id=uuid4())
            )
        # A report deleted with a year's simulation: the window run is
        # inserted first, so the report's own key refuses it.
        with pytest.raises(RerunRecordDeletedError), connection.begin_nested():
            in_session(
                connection,
                insert_window_rerun,
                replace(rerun, report_id=uuid4(), years=(*rerun.years[:2], gone_year)),
            )
        with (
            pytest.raises(EconomyRecordReferenceError) as refused,
            connection.begin_nested(),
        ):
            in_session(
                connection,
                insert_window_rerun,
                replace(rerun, years=(*rerun.years[:2], gone_year)),
            )

    assert (refused.value.table_name, refused.value.column_name) == (
        "simulation_runs",
        "simulation_id",
    )


@pytest.mark.parametrize(
    "status",
    [ReportRunStatus.PENDING, ReportRunStatus.RUNNING, ReportRunStatus.SUCCEEDED],
)
def test_a_forced_window_rerun_is_an_extra_run_beside_any_run_on_its_versions(
    public_api_database_url, status: ReportRunStatus
) -> None:
    """Answer 3: every year's report run and simulation runs are marked forced."""
    with rolled_back_transaction(public_api_database_url) as connection:
        economy = insert_economy_catalog(connection)
        stored = _stored_window(connection, economy, window_status=status)
        rerun = replace(
            _window_rerun_of(stored, economy, recalculate=True), versions=VERSIONS
        )
        act_as_the_service(connection)

        in_session(connection, insert_window_rerun, rerun)
        window_run = _row(connection, "budget_window_runs", rerun.window_run_id)
        year_runs = [
            _row(connection, "report_runs", year.report_run_id) for year in rerun.years
        ]
        simulation_runs = [
            _row(connection, "simulation_runs", side.simulation_run_id)
            for year in rerun.years
            for side in (year.baseline, year.reform)
        ]

    assert (window_run["recalculate"], window_run["status"]) == (
        True,
        ReportRunStatus.PENDING,
    )
    assert all(run["forced"] for run in year_runs)
    assert len(simulation_runs) == 2 * len(WINDOW_YEARS)
    assert all(run["forced"] for run in simulation_runs)


def _runless_window(
    connection: Connection, economy: EconomyCatalog, *, spm: dict | None = None
) -> FoundBudgetWindowWithoutRun:
    """Create a keyed window of current law against current law, with no run."""
    definition = EconomyReportDefinition(
        country="us",
        baseline=CURRENT_LAW,
        reform=CURRENT_LAW,
        dataset_name="populace_us_2024",
        region_code="us",
        year=WINDOW_YEARS[0],
        budget_window_size=len(WINDOW_YEARS),
        spm=spm,
    )
    return in_session(
        connection,
        find_or_create_budget_window_without_run,
        KeyedBudgetWindowWithoutRun(
            definition=definition,
            report_id=uuid4(),
            tax_benefit_model_id=economy.catalog.model_id,
            population=economy.population(year=WINDOW_YEARS[0]),
            inputs={} if spm is None else {"spm": spm},
            years=tuple(
                WindowYearDefinition(
                    year=year,
                    baseline_simulation_id=uuid4(),
                    reform_simulation_id=uuid4(),
                )
                for year in WINDOW_YEARS
            ),
        ),
    )


@pytest.mark.parametrize(
    "spm",
    [None, {"geography_kind": "national"}],
    ids=["no_spm_selection", "spm_selection"],
)
def test_a_keyed_window_with_no_window_run_names_each_years_simulations_by_key(
    public_api_database_url, spm: dict | None
) -> None:
    """D4 · 0: a window created without a run can be re-run for its first run.

    The SPM selection is the one key field read back from the report's
    stored options.
    """
    with rolled_back_transaction(public_api_database_url) as connection:
        economy = insert_economy_catalog(connection)
        act_as_the_service(connection)
        found = _runless_window(connection, economy, spm=spm)

        definition = in_session(connection, read_report_definition, found.report_id)

    assert definition is not None
    assert (definition.kind, definition.keyed) == ("budget_window", True)
    assert definition.window_years == found.years


def test_a_keyed_window_with_no_window_run_whose_row_lost_its_key_has_no_years(
    public_api_database_url,
) -> None:
    """Years are found by key only when the report's own key still matches it."""
    with rolled_back_transaction(public_api_database_url) as connection:
        economy = insert_economy_catalog(connection)
        act_as_the_service(connection)
        found = _runless_window(connection, economy)
        connection.execute(text("RESET ROLE"))
        # Its window's first two years' simulations still exist under their
        # keys, so only the report's own key tells this window apart.
        connection.execute(
            text("UPDATE public.reports SET budget_window_size = 2 WHERE id = :id"),
            {"id": found.report_id},
        )
        act_as_the_service(connection)

        definition = in_session(connection, read_report_definition, found.report_id)

    assert definition is not None
    assert definition.window_years == ()


def test_a_rerun_gives_a_keyed_window_with_no_window_run_its_first_window_run(
    public_api_database_url,
) -> None:
    with rolled_back_transaction(public_api_database_url) as connection:
        economy = insert_economy_catalog(connection)
        act_as_the_service(connection)
        found = _runless_window(connection, economy)
        definition = in_session(connection, read_report_definition, found.report_id)
        assert definition is not None
        rerun = NewWindowRerun(
            report_id=found.report_id,
            window_run_id=uuid4(),
            population=economy.population(year=WINDOW_YEARS[0]),
            versions=VERSIONS,
            recalculate=False,
            years=tuple(
                WindowRerunYear(
                    year=year.year,
                    report_run_id=uuid4(),
                    baseline=RerunSide(
                        simulation_id=year.baseline_simulation_id,
                        simulation_run_id=uuid4(),
                    ),
                    reform=RerunSide(
                        simulation_id=year.reform_simulation_id,
                        simulation_run_id=uuid4(),
                    ),
                )
                for year in definition.window_years
            ),
        )

        created = in_session(connection, insert_window_rerun, rerun)
        year_runs = [
            _row(connection, "report_runs", year.report_run_id)
            for year in created.years
        ]

    assert (created.window_run.id, created.window_run.inserted) == (
        rerun.window_run_id,
        True,
    )
    assert [year_run["year"] for year_run in year_runs] == list(WINDOW_YEARS)
    assert {year_run["budget_window_run_id"] for year_run in year_runs} == {
        rerun.window_run_id
    }


def test_a_window_run_landing_while_a_runless_windows_definition_is_read_keeps_years(
    public_api_database_url,
) -> None:
    """Review round 1's bug 1: another request's window run lands mid-read.

    The read's statements each see what has been committed when they run, so
    a window run another request commits between them is seen by the later
    ones only. Inserted after the read's first statement naming window runs,
    it stands in for that commit.
    """
    with rolled_back_transaction(public_api_database_url) as connection:
        economy = insert_economy_catalog(connection)
        act_as_the_service(connection)
        found = _runless_window(connection, economy)
        landed: list[UUID] = []

        def land_a_window_run(
            statement_connection, _cursor, statement, _parameters, _context, _many
        ) -> None:
            if landed or "budget_window_runs" not in statement:
                return
            window_run_id = uuid4()
            dbapi_connection = statement_connection.connection.dbapi_connection
            with dbapi_connection.cursor() as other_cursor:
                other_cursor.execute(
                    "INSERT INTO public.budget_window_runs (id, report_id, "
                    "tax_benefit_model_version_id, policyengine_version, "
                    "recalculate, status) VALUES (%s, %s, %s, %s, false, 'pending')",
                    (
                        window_run_id,
                        found.report_id,
                        economy.catalog.version_id,
                        VERSIONS.policyengine_version,
                    ),
                )
            landed.append(window_run_id)

        event.listen(connection, "after_cursor_execute", land_a_window_run)
        try:
            definition = in_session(connection, read_report_definition, found.report_id)
        finally:
            event.remove(connection, "after_cursor_execute", land_a_window_run)

    assert len(landed) == 1
    assert definition is not None
    assert definition.window_years == found.years


def test_a_rerun_read_before_another_requests_window_run_joins_that_window_run(
    public_api_database_url,
) -> None:
    """Review round 2: years read by key, then another request's window run.

    A window run created after the re-run's definition read names the
    simulations the read found by key, so the re-run's write joins it.
    """
    with rolled_back_transaction(public_api_database_url) as connection:
        economy = insert_economy_catalog(connection)
        act_as_the_service(connection)
        runless = _runless_window(connection, economy)
        definition = in_session(connection, read_report_definition, runless.report_id)
        assert definition is not None
        created_after_the_read = _keyed_window(connection, economy)
        rerun = NewWindowRerun(
            report_id=runless.report_id,
            window_run_id=uuid4(),
            population=economy.population(year=WINDOW_YEARS[0]),
            versions=VERSIONS,
            recalculate=False,
            years=tuple(
                WindowRerunYear(
                    year=year.year,
                    report_run_id=uuid4(),
                    baseline=RerunSide(
                        simulation_id=year.baseline_simulation_id,
                        simulation_run_id=uuid4(),
                    ),
                    reform=RerunSide(
                        simulation_id=year.reform_simulation_id,
                        simulation_run_id=uuid4(),
                    ),
                )
                for year in definition.window_years
            ),
        )

        joined = in_session(connection, insert_window_rerun, rerun)

    assert created_after_the_read.report_id == runless.report_id
    assert (joined.window_run.id, joined.window_run.inserted) == (
        created_after_the_read.window_run.id,
        False,
    )
    assert [year.report_run_id for year in joined.years] == [
        year.report_run_id for year in created_after_the_read.years
    ]
