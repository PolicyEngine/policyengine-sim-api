"""The Modal worker role's reads and writes of a household run's extra calculations.

The simulation service inserts an extra calculation of a household
simulation run pending, and may record the Modal call it starts. The
household function's call then claims it under its call, as a cliff result
is claimed, and records the calculated household, or the failure, only while
its call holds it running; the stuck-run sweep fails one no call finishes. The
function also reads the variables each side's run records. These run against
a disposable Postgres that API v1's v2 migrations created, connected
as the Modal worker role (see ``report_run_database``).
"""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid4

import pytest
from household_report_database import (
    remove_household_report_run,
    seed_household_report_run,
)
from policyengine_simulation_persistence.worker_stores import (
    ActiveRun,
    HouseholdReportRunStore,
    RunKind,
    RunStatus,
    RunWrite,
)
from report_run_database import NOW, worker_database_url
from sqlalchemy import insert

if TYPE_CHECKING:
    from collections.abc import Iterator

    from household_report_database import SeededHouseholdReportRun
    from report_run_database import ReportRunSeeder

LATER = NOW + timedelta(minutes=5)
CALL = "fc-extra-calculation"
OTHER_CALL = "fc-other"
VARIABLES = ["age", "marginal_tax_rate"]
# What the household function stores: a household function's result document.
RESULT: dict[str, Any] = {
    "status": "succeeded",
    "output": {"household": {"people": {"you": {"marginal_tax_rate": {"2026": 0.3}}}}},
}


@pytest.fixture
def store() -> HouseholdReportRunStore:
    return HouseholdReportRunStore(worker_database_url())


@pytest.fixture
def seeded_report(seeder: ReportRunSeeder) -> Iterator[SeededHouseholdReportRun]:
    seeded = seed_household_report_run(seeder)
    try:
        yield seeded
    finally:
        # Deleting the runs deletes their calculations and variable lists.
        remove_household_report_run(seeder, seeded)


def _simulation_of(seeder: ReportRunSeeder, simulation_run_id: UUID) -> UUID:
    return seeder.row("simulation_runs", simulation_run_id)["simulation_id"]


def _insert_calculation(
    seeder: ReportRunSeeder,
    simulation_run_id: UUID,
    *,
    modal_call_id: str | None = None,
) -> UUID:
    """Insert a pending extra calculation of the run, as the service does."""
    calculation_id = uuid4()
    with seeder.engine.begin() as connection:
        connection.execute(
            insert(seeder.table("household_run_calculations")).values(
                id=calculation_id,
                created_at=NOW,
                updated_at=NOW,
                simulation_run_id=simulation_run_id,
                simulation_id=_simulation_of(seeder, simulation_run_id),
                simulation_type="household",
                variables=VARIABLES,
                # No axes: left out, so the column is SQL NULL, not JSON null.
                key_version=1,
                calculation_key="a" * 64,
                status="pending",
                modal_call_id=modal_call_id,
            )
        )
    return calculation_id


def test_a_runs_recorded_variables_are_read(
    store: HouseholdReportRunStore,
    seeder: ReportRunSeeder,
    seeded_report: SeededHouseholdReportRun,
) -> None:
    """A run with no row calculates every variable: None."""
    run_id = seeded_report.baseline_simulation_run_id
    with seeder.engine.begin() as connection:
        connection.execute(
            insert(seeder.table("household_run_variables")).values(
                simulation_run_id=run_id,
                simulation_id=_simulation_of(seeder, run_id),
                simulation_type="household",
                variables=VARIABLES,
            )
        )

    assert store.household_run_variables(run_id) == tuple(VARIABLES)
    assert seeded_report.reform_simulation_run_id is not None
    assert store.household_run_variables(seeded_report.reform_simulation_run_id) is (
        None
    )


def test_a_calculation_is_claimed_and_completed_only_under_its_call(
    store: HouseholdReportRunStore,
    seeder: ReportRunSeeder,
    seeded_report: SeededHouseholdReportRun,
) -> None:
    calculation_id = _insert_calculation(
        seeder, seeded_report.baseline_simulation_run_id, modal_call_id=CALL
    )

    by_other_call = store.claim_household_run_calculation(
        calculation_id, modal_call_id=OTHER_CALL, claimed_at=NOW
    )
    claimed = store.claim_household_run_calculation(
        calculation_id, modal_call_id=CALL, claimed_at=NOW
    )
    completed_by_other = store.complete_household_run_calculation(
        calculation_id, modal_call_id=OTHER_CALL, result=RESULT, completed_at=LATER
    )
    completed = store.complete_household_run_calculation(
        calculation_id, modal_call_id=CALL, result=RESULT, completed_at=LATER
    )
    failed_after = store.fail_household_run_calculation(
        calculation_id,
        modal_call_id=CALL,
        error_message="household_function_error: late",
        failed_at=LATER,
    )

    assert by_other_call == RunWrite(changed=False, status=RunStatus.PENDING)
    assert claimed == RunWrite(changed=True, status=RunStatus.RUNNING)
    assert completed_by_other == RunWrite(changed=False, status=RunStatus.RUNNING)
    assert completed == RunWrite(changed=True, status=RunStatus.SUCCEEDED)
    assert failed_after == RunWrite(changed=False, status=RunStatus.SUCCEEDED)
    row = seeder.row("household_run_calculations", calculation_id)
    assert (row["status"], row["result"], row["error_message"]) == (
        "succeeded",
        RESULT,
        None,
    )
    assert (row["started_at"], row["completed_at"]) == (NOW, LATER)


def test_a_calculation_with_no_call_is_claimed_and_fails_with_its_summary(
    store: HouseholdReportRunStore,
    seeder: ReportRunSeeder,
    seeded_report: SeededHouseholdReportRun,
) -> None:
    calculation_id = _insert_calculation(
        seeder, seeded_report.baseline_simulation_run_id
    )

    claimed = store.claim_household_run_calculation(
        calculation_id, modal_call_id=CALL, claimed_at=NOW
    )
    failed = store.fail_household_run_calculation(
        calculation_id,
        modal_call_id=CALL,
        error_message="invalid_inputs: Unrecognized variable",
        failed_at=LATER,
    )

    assert claimed == RunWrite(changed=True, status=RunStatus.RUNNING)
    assert failed == RunWrite(changed=True, status=RunStatus.FAILED)
    row = seeder.row("household_run_calculations", calculation_id)
    assert (row["status"], row["result"], row["error_message"]) == (
        "failed",
        None,
        "invalid_inputs: Unrecognized variable",
    )
    assert row["completed_at"] == LATER


def test_a_missing_calculation_raises_lookup_error(
    store: HouseholdReportRunStore,
) -> None:
    missing_id = uuid4()

    with pytest.raises(LookupError, match=f"household run calculation {missing_id}"):
        store.claim_household_run_calculation(
            missing_id, modal_call_id=CALL, claimed_at=NOW
        )


def test_the_sweep_lists_and_fails_a_stuck_calculation_once(
    store: HouseholdReportRunStore,
    seeder: ReportRunSeeder,
    seeded_report: SeededHouseholdReportRun,
) -> None:
    """A calculation counts from its creation until its first claim."""
    calculation_id = _insert_calculation(
        seeder, seeded_report.baseline_simulation_run_id, modal_call_id=CALL
    )

    not_yet = store.list_active_runs(
        RunKind.HOUSEHOLD_RUN_CALCULATION, active_since_before=NOW
    )
    listed = store.list_active_runs(
        RunKind.HOUSEHOLD_RUN_CALCULATION, active_since_before=LATER
    )
    stuck = ActiveRun(
        kind=RunKind.HOUSEHOLD_RUN_CALCULATION,
        run_id=calculation_id,
        status=RunStatus.PENDING,
        modal_call_id=CALL,
    )
    failed = store.fail_stuck_run(
        stuck, error_message="stuck_run: no call finished it", failed_at=LATER
    )
    again = store.fail_stuck_run(
        stuck, error_message="stuck_run: no call finished it", failed_at=LATER
    )

    assert calculation_id not in {run.run_id for run in not_yet}
    assert stuck in listed
    assert failed == RunWrite(changed=True, status=RunStatus.FAILED)
    assert again == RunWrite(changed=False, status=RunStatus.FAILED)
    assert seeder.row("household_run_calculations", calculation_id)["status"] == (
        "failed"
    )
