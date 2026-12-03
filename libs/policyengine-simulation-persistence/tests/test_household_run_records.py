"""The variables a household report's runs calculate, and their extra calculations.

A household report's create or re-run may list the variables its runs
calculate: each simulation run it inserts records the list, sorted, in
``household_run_variables``, and a run it joins keeps its own. An extra
calculation of a household run (``household_run_calculations``) is found,
or inserted pending, by the run and a key of its variables and axes; one
that failed never counts. These run against a database API v1's own v2
migration chain built (``PUBLIC_API_SCHEMA_DATABASE_URL``), as the
simulation service's role, in a transaction rolled back afterwards.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid4

import pytest
from conftest import (
    act_as_the_service,
    in_session,
    rolled_back_transaction,
    session_factory_on,
)
from household_report_rows import insert_household_report_rows
from policyengine_simulation_persistence import (
    HOUSEHOLD_CALCULATION_KEY_VERSION,
    FoundHouseholdRunCalculation,
    HouseholdReportDefinition,
    HouseholdRerunSide,
    HouseholdRunCalculationStore,
    KeyedHouseholdReport,
    NewHouseholdReportRerun,
    NewHouseholdRunCalculation,
    ProposedSide,
    ReportRunStatus,
    RunVersions,
    SideRun,
    SimulationChoice,
    SimulationStatus,
    StoredReportRun,
    fail_unstarted_household_run_calculation,
    find_or_create_household_report,
    find_or_insert_household_run_calculations,
    household_calculation_key,
    insert_household_report_rerun,
    read_report_run,
    record_household_run_calculation_call,
)
from public_api_rows import (
    insert_catalog_version,
    insert_household,
    insert_model,
    insert_policy,
)
from sqlalchemy import text

if TYPE_CHECKING:
    from household_report_rows import StoredHouseholdReport
    from public_api_rows import CatalogVersion
    from sqlalchemy import Connection

pytestmark = pytest.mark.public_api_schema

STATEMENT_TIMEOUT_MILLISECONDS = 5_000
VERSIONS = RunVersions(country_package_version="1.764.6", policyengine_version="6.17.1")
CURRENT_LAW = SimulationChoice(policy_id=None, dynamic_id=None)
DOCUMENT = {
    "people": [
        {
            "id": "you",
            "values": {"age": 40},
            "memberships": {"household": "your household"},
        }
    ],
    "household": [{"id": "your household", "values": {}}],
}
# A request's list, unsorted, and the list each run it inserts records.
LISTED = ("household_net_income", "employment_income", "age")
RECORDED = ["age", "employment_income", "household_net_income"]
EARNINGS_AXES: list[Any] = [
    [{"name": "employment_income", "count": 5, "min": 0, "max": 100_000}]
]


def _catalog(connection: Connection) -> CatalogVersion:
    return insert_catalog_version(
        connection,
        country="us",
        model_id=insert_model(connection, "us"),
        policyengine_version=VERSIONS.policyengine_version,
    )


def _household(connection: Connection) -> UUID:
    return insert_household(
        connection, country="us", default_year=2026, document=DOCUMENT
    )


def _keyed_report(  # what the request names, then its list
    catalog: CatalogVersion,
    household_id: UUID,
    *,
    reform: SimulationChoice | None,
    variables: tuple[str, ...] | None,
) -> KeyedHouseholdReport:
    """Return a request's household report, with fresh IDs to propose."""
    return KeyedHouseholdReport(
        definition=HouseholdReportDefinition(
            country="us",
            baseline=CURRENT_LAW,
            reform=reform,
            household_id=household_id,
            year=2026,
        ),
        report_id=uuid4(),
        run_id=uuid4(),
        baseline=ProposedSide(simulation_id=uuid4(), simulation_run_id=uuid4()),
        reform=(
            None
            if reform is None
            else ProposedSide(simulation_id=uuid4(), simulation_run_id=uuid4())
        ),
        tax_benefit_model_id=catalog.model_id,
        tax_benefit_model_version_id=catalog.version_id,
        versions=VERSIONS,
        variables=variables,
    )


def _recorded_variables(connection: Connection) -> dict[UUID, list[str]]:
    """Return each run's recorded list, by simulation run ID."""
    rows = connection.execute(
        text("SELECT simulation_run_id, variables FROM public.household_run_variables")
    )
    return {row.simulation_run_id: row.variables for row in rows}


def test_a_household_reports_list_is_recorded_sorted_for_each_run_it_inserts(
    public_api_database_url,
) -> None:
    with rolled_back_transaction(public_api_database_url) as connection:
        catalog = _catalog(connection)
        reform = SimulationChoice(
            policy_id=insert_policy(connection, catalog), dynamic_id=None
        )
        request = _keyed_report(
            catalog, _household(connection), reform=reform, variables=LISTED
        )
        act_as_the_service(connection)

        found = in_session(connection, find_or_create_household_report, request)
        recorded = _recorded_variables(connection)

    assert found.reform is not None
    assert recorded == {
        found.baseline.simulation_run_id: RECORDED,
        found.reform.simulation_run_id: RECORDED,
    }


def test_a_request_that_joins_runs_records_nothing_of_its_own(
    public_api_database_url,
) -> None:
    """A joined run keeps its list, or, recorded without one, every variable."""
    with rolled_back_transaction(public_api_database_url) as connection:
        catalog = _catalog(connection)
        household_id = _household(connection)
        reform = SimulationChoice(
            policy_id=insert_policy(connection, catalog), dynamic_id=None
        )
        act_as_the_service(connection)
        first = in_session(
            connection,
            find_or_create_household_report,
            _keyed_report(catalog, household_id, reform=reform, variables=LISTED),
        )
        recorded = _recorded_variables(connection)

        identical = in_session(
            connection,
            find_or_create_household_report,
            _keyed_report(catalog, household_id, reform=reform, variables=("age",)),
        )
        # A new report run on the first report's baseline run.
        baseline_alone = in_session(
            connection,
            find_or_create_household_report,
            _keyed_report(catalog, household_id, reform=None, variables=("age",)),
        )
        recorded_after = _recorded_variables(connection)

    assert identical.run.id == first.run.id
    assert baseline_alone.run.inserted is True
    assert baseline_alone.baseline.simulation_run_id == (
        first.baseline.simulation_run_id
    )
    assert recorded_after == recorded


def test_a_policy_compared_with_itself_records_its_one_run_once(
    public_api_database_url,
) -> None:
    with rolled_back_transaction(public_api_database_url) as connection:
        catalog = _catalog(connection)
        request = _keyed_report(
            catalog, _household(connection), reform=CURRENT_LAW, variables=LISTED
        )
        act_as_the_service(connection)

        found = in_session(connection, find_or_create_household_report, request)
        recorded = _recorded_variables(connection)

    assert recorded == {found.baseline.simulation_run_id: RECORDED}


def test_a_request_without_a_list_records_none(public_api_database_url) -> None:
    """Such a run calculates every variable, as every run did before lists."""
    with rolled_back_transaction(public_api_database_url) as connection:
        catalog = _catalog(connection)
        request = _keyed_report(
            catalog, _household(connection), reform=None, variables=None
        )
        act_as_the_service(connection)

        found = in_session(connection, find_or_create_household_report, request)
        recorded = _recorded_variables(connection)

    assert found.run.inserted is True
    assert recorded == {}


def _stored_report(connection: Connection, catalog: CatalogVersion):
    """Insert a household report with no key and its first runs, as the superuser."""
    return insert_household_report_rows(
        connection,
        catalog,
        household_id=_household(connection),
        year=2026,
        versions=VERSIONS,
        reform_policy_id=insert_policy(connection, catalog),
    )


def test_a_reruns_list_is_recorded_for_each_run_it_inserts(
    public_api_database_url,
) -> None:
    with rolled_back_transaction(public_api_database_url) as connection:
        catalog = _catalog(connection)
        report = _stored_report(connection, catalog)
        assert report.reform is not None
        rerun = NewHouseholdReportRerun(
            report_id=report.id,
            run_id=uuid4(),
            tax_benefit_model_version_id=catalog.version_id,
            year=2026,
            versions=VERSIONS,
            baseline=HouseholdRerunSide(
                simulation_id=report.baseline.simulation_id, simulation_run_id=uuid4()
            ),
            reform=HouseholdRerunSide(
                simulation_id=report.reform.simulation_id, simulation_run_id=uuid4()
            ),
            forced=True,
            variables=LISTED,
        )
        act_as_the_service(connection)

        created = in_session(connection, insert_household_report_rerun, rerun)
        recorded = _recorded_variables(connection)

    assert created.inserted is True
    assert recorded == dict.fromkeys(rerun.simulation_run_ids, RECORDED)


NEXT_VERSIONS = replace(VERSIONS, country_package_version="1.764.7")


def _unforced_rerun(
    report: StoredHouseholdReport,
    catalog: CatalogVersion,
    *,
    versions: RunVersions,
    variables: tuple[str, ...],
) -> NewHouseholdReportRerun:
    """Return a keyed report's re-run of both sides, proposing fresh run IDs."""
    assert report.reform is not None
    return NewHouseholdReportRerun(
        report_id=report.id,
        run_id=uuid4(),
        tax_benefit_model_version_id=catalog.version_id,
        year=2026,
        versions=versions,
        baseline=HouseholdRerunSide(
            simulation_id=report.baseline.simulation_id, simulation_run_id=uuid4()
        ),
        reform=HouseholdRerunSide(
            simulation_id=report.reform.simulation_id, simulation_run_id=uuid4()
        ),
        forced=False,
        variables=variables,
    )


def _fail(connection: Connection, table: str, row_id: UUID) -> None:
    """Fail a run as the superuser, then act as the service again."""
    connection.execute(text("RESET ROLE"))
    connection.execute(
        text(
            f"UPDATE public.{table} SET status = 'failed', "  # noqa: S608  # a test's own table name
            "error_message = 'failed', completed_at = now() WHERE id = :id"
        ),
        {"id": row_id},
    )
    act_as_the_service(connection)


def test_an_unforced_reruns_list_is_recorded_only_for_runs_it_inserts(
    public_api_database_url,
) -> None:
    """A re-run joining the report's run, or a side's run, records nothing on it."""
    with rolled_back_transaction(public_api_database_url) as connection:
        catalog = _catalog(connection)
        report = _stored_report(connection, catalog)
        act_as_the_service(connection)
        # The report's run on VERSIONS hasn't failed, so the re-run joins it.
        joined = in_session(
            connection,
            insert_household_report_rerun,
            _unforced_rerun(report, catalog, versions=VERSIONS, variables=LISTED),
        )
        recorded_after_joining = _recorded_variables(connection)
        inserted = in_session(
            connection,
            insert_household_report_rerun,
            _unforced_rerun(report, catalog, versions=NEXT_VERSIONS, variables=LISTED),
        )
        recorded_after_inserting = _recorded_variables(connection)
        # That report run and its reform's run fail; its baseline's run hasn't.
        assert inserted.reform_simulation_run_id is not None
        _fail(connection, "report_runs", inserted.id)
        _fail(connection, "simulation_runs", inserted.reform_simulation_run_id)
        mixed = in_session(
            connection,
            insert_household_report_rerun,
            _unforced_rerun(
                report, catalog, versions=NEXT_VERSIONS, variables=("age",)
            ),
        )
        recorded_after_mixing = _recorded_variables(connection)

    assert (joined.inserted, recorded_after_joining) == (False, {})
    assert inserted.inserted is True
    assert recorded_after_inserting == {
        inserted.baseline_simulation_run_id: RECORDED,
        inserted.reform_simulation_run_id: RECORDED,
    }
    assert mixed.inserted is True
    assert mixed.baseline_simulation_run_id == inserted.baseline_simulation_run_id
    assert mixed.reform_simulation_run_id is not None
    assert recorded_after_mixing == {
        **recorded_after_inserting,
        mixed.reform_simulation_run_id: ["age"],
    }


def test_a_calculation_key_names_the_sorted_variables_and_the_axes() -> None:
    """The key is the SHA-256 of the two as canonical JSON, the list sorted."""
    canonical = json.dumps(
        {"axes": EARNINGS_AXES, "variables": RECORDED},
        sort_keys=True,
        separators=(",", ":"),
    )

    assert household_calculation_key(LISTED, EARNINGS_AXES) == (
        hashlib.sha256(canonical.encode()).hexdigest()
    )
    assert household_calculation_key(LISTED, None) == household_calculation_key(
        tuple(reversed(LISTED)), None
    )
    assert household_calculation_key(LISTED, None) != household_calculation_key(
        LISTED, EARNINGS_AXES
    )
    assert HOUSEHOLD_CALCULATION_KEY_VERSION == 1


def _calculation(
    report: StoredHouseholdReport,
    *,
    variables: tuple[str, ...] = LISTED,
    axes: list[Any] | None = None,
) -> NewHouseholdRunCalculation:
    """Return an extra calculation of the report's baseline run, with a fresh ID."""
    return NewHouseholdRunCalculation(
        id=uuid4(),
        simulation_run_id=report.baseline.simulation_run_id,
        simulation_id=report.baseline.simulation_id,
        variables=variables,
        axes=axes,
    )


def _calculation_row(connection: Connection, calculation_id: UUID) -> dict[str, Any]:
    row = connection.execute(
        text("SELECT * FROM public.household_run_calculations WHERE id = :id"),
        {"id": calculation_id},
    ).mappings()
    return dict(row.one())


def test_an_extra_calculation_is_inserted_pending_then_joined(
    public_api_database_url,
) -> None:
    with rolled_back_transaction(public_api_database_url) as connection:
        report = _stored_report(connection, _catalog(connection))
        proposed = _calculation(report, axes=EARNINGS_AXES)
        act_as_the_service(connection)

        found = in_session(
            connection, find_or_insert_household_run_calculations, [proposed]
        )
        row = _calculation_row(connection, proposed.id)
        identical = in_session(
            connection,
            find_or_insert_household_run_calculations,
            [replace(proposed, id=uuid4(), variables=tuple(reversed(LISTED)))],
        )

    run_id = report.baseline.simulation_run_id
    assert found == {
        run_id: FoundHouseholdRunCalculation(
            id=proposed.id,
            simulation_run_id=run_id,
            inserted=True,
            status=SimulationStatus.PENDING,
        )
    }
    assert identical == {run_id: replace(found[run_id], inserted=False)}
    assert {
        name: row[name]
        for name in (
            "simulation_run_id",
            "simulation_id",
            "simulation_type",
            "variables",
            "axes",
            "key_version",
            "calculation_key",
            "status",
            "modal_call_id",
            "result",
        )
    } == {
        "simulation_run_id": run_id,
        "simulation_id": report.baseline.simulation_id,
        "simulation_type": "household",
        "variables": RECORDED,
        "axes": EARNINGS_AXES,
        "key_version": HOUSEHOLD_CALCULATION_KEY_VERSION,
        "calculation_key": household_calculation_key(LISTED, EARNINGS_AXES),
        "status": "pending",
        "modal_call_id": None,
        "result": None,
    }


def test_other_variables_or_axes_are_another_calculation_of_the_run(
    public_api_database_url,
) -> None:
    with rolled_back_transaction(public_api_database_url) as connection:
        report = _stored_report(connection, _catalog(connection))
        act_as_the_service(connection)

        calculations = [
            _calculation(report),
            _calculation(report, axes=EARNINGS_AXES),
            _calculation(report, variables=("age",)),
        ]
        found = [
            in_session(
                connection, find_or_insert_household_run_calculations, [proposed]
            )[report.baseline.simulation_run_id]
            for proposed in calculations
        ]

    assert [calculation.inserted for calculation in found] == [True, True, True]
    assert len({calculation.id for calculation in found}) == len(calculations)


def test_each_run_named_gets_its_own_calculation(public_api_database_url) -> None:
    with rolled_back_transaction(public_api_database_url) as connection:
        report = _stored_report(connection, _catalog(connection))
        assert report.reform is not None
        baseline = _calculation(report)
        reform = replace(
            baseline,
            id=uuid4(),
            simulation_run_id=report.reform.simulation_run_id,
            simulation_id=report.reform.simulation_id,
        )
        act_as_the_service(connection)

        found = in_session(
            connection, find_or_insert_household_run_calculations, [reform, baseline]
        )

    assert {run_id: calculation.id for run_id, calculation in found.items()} == {
        report.baseline.simulation_run_id: baseline.id,
        report.reform.simulation_run_id: reform.id,
    }


def test_a_failed_calculation_never_counts(public_api_database_url) -> None:
    """Modal refused its call, so the next identical request starts another."""
    with rolled_back_transaction(public_api_database_url) as connection:
        report = _stored_report(connection, _catalog(connection))
        proposed = _calculation(report)
        act_as_the_service(connection)
        in_session(connection, find_or_insert_household_run_calculations, [proposed])

        failed = in_session(
            connection,
            fail_unstarted_household_run_calculation,
            household_run_calculation_id=proposed.id,
            error_message="modal_call_refused: Modal did not accept the call.",
        )
        again = in_session(
            connection,
            find_or_insert_household_run_calculations,
            [replace(proposed, id=uuid4())],
        )
        failed_row = _calculation_row(connection, proposed.id)

    assert failed is True
    assert failed_row["status"] == "failed"
    assert failed_row["completed_at"] is not None
    (calculation,) = again.values()
    assert calculation.inserted is True
    assert calculation.id != proposed.id


def test_a_calculations_call_is_recorded_while_it_is_pending_with_none(
    public_api_database_url,
) -> None:
    with rolled_back_transaction(public_api_database_url) as connection:
        report = _stored_report(connection, _catalog(connection))
        proposed = _calculation(report)
        act_as_the_service(connection)
        in_session(connection, find_or_insert_household_run_calculations, [proposed])

        recorded = in_session(
            connection,
            record_household_run_calculation_call,
            household_run_calculation_id=proposed.id,
            modal_call_id="fc-extra",
        )
        again = in_session(
            connection,
            record_household_run_calculation_call,
            household_run_calculation_id=proposed.id,
            modal_call_id="fc-other",
        )
        not_failed = in_session(
            connection,
            fail_unstarted_household_run_calculation,
            household_run_calculation_id=proposed.id,
            error_message="modal_call_refused: Modal did not accept the call.",
        )
        missing = in_session(
            connection,
            record_household_run_calculation_call,
            household_run_calculation_id=uuid4(),
            modal_call_id="fc-extra",
        )
        row = _calculation_row(connection, proposed.id)

    assert (recorded, again, missing) == (
        SimulationStatus.PENDING,
        SimulationStatus.PENDING,
        None,
    )
    assert not_failed is False
    assert (row["status"], row["modal_call_id"]) == ("pending", "fc-extra")


def test_a_report_run_is_read_with_each_sides_simulation_and_run(
    public_api_database_url,
) -> None:
    with rolled_back_transaction(public_api_database_url) as connection:
        catalog = _catalog(connection)
        report = _stored_report(connection, catalog)
        other = _stored_report(connection, catalog)
        act_as_the_service(connection)

        stored = in_session(
            connection,
            read_report_run,
            report_id=report.id,
            report_run_id=report.run_id,
        )
        of_another_report = in_session(
            connection, read_report_run, report_id=other.id, report_run_id=report.run_id
        )
        missing = in_session(
            connection, read_report_run, report_id=report.id, report_run_id=uuid4()
        )

    assert report.reform is not None
    assert stored == StoredReportRun(
        id=report.run_id,
        report_id=report.id,
        status=ReportRunStatus.PENDING,
        versions=VERSIONS,
        baseline=SideRun(
            simulation_id=report.baseline.simulation_id,
            simulation_run_id=report.baseline.simulation_run_id,
        ),
        reform=SideRun(
            simulation_id=report.reform.simulation_id,
            simulation_run_id=report.reform.simulation_run_id,
        ),
    )
    assert (of_another_report, missing) == (None, None)


def test_the_store_reads_a_report_with_its_run_and_writes_calculations(
    public_api_database_url,
) -> None:
    """Each operation is a transaction of its own; a run of another report is None."""
    with rolled_back_transaction(public_api_database_url) as connection:
        catalog = _catalog(connection)
        report = _stored_report(connection, catalog)
        act_as_the_service(connection)
        store = HouseholdRunCalculationStore.from_session_factory(
            session_factory_on(connection),
            statement_timeout_milliseconds=STATEMENT_TIMEOUT_MILLISECONDS,
        )
        proposed = _calculation(report)

        read = store.read_report_with_run(report.id, report.run_id)
        unknown_run = store.read_report_with_run(report.id, uuid4())
        unknown_report = store.read_report_with_run(uuid4(), report.run_id)
        found = store.find_or_create_calculations([proposed])
        recorded = store.record_calculation_call(proposed.id, "fc-extra")
        failed = store.fail_unstarted_calculation(proposed.id, "modal_call_refused: x")

    assert read.definition is not None
    assert read.definition.kind == "household"
    assert read.run is not None
    assert read.run.id == report.run_id
    assert unknown_run.definition is not None
    assert unknown_run.run is None
    assert (unknown_report.definition, unknown_report.run) == (None, None)
    assert found[report.baseline.simulation_run_id].inserted is True
    assert recorded == SimulationStatus.PENDING
    assert failed is False
