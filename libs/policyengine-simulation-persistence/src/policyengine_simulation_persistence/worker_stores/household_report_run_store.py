"""Conditional writes to a household report run and its simulation runs.

A household report calculates one stored household under a baseline and,
optionally, a reform: each side is a household simulation run, and the
report run names them. One household function call calculates the whole
report run, as the Modal worker role. It claims the report run and each
simulation run with ``ReportRunStore``'s claims, under its own Modal call
ID, reads which simulation runs the report run names, then records each
run's ``HouseholdExecutionResult`` or ``HouseholdExecutionFailure``
document in ``household_result``, and marks the report run succeeded or
failed. Each write here applies only while the call
still holds its row running. A call that stops fails each run it holds with
``ReportRunStore.fail_simulation_run``, given its own call ID, so a run
another call holds, which other report runs may share, is left alone; a run
whose holding call ended without an outcome is failed with
``fail_simulation_run_held_by``.

A run calculates the variables it records in ``household_run_variables``,
or every variable when it records none (``household_run_variables``). An
extra calculation of a run, of other variables or across axes, is claimed,
completed and failed the same way, under its own call: the simulation
service inserts it pending, and the stuck-run sweep fails one no call
finishes.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sqlalchemy import func, or_, select, update

from policyengine_simulation_persistence.household_run_tables import (
    HouseholdRunCalculation,
    HouseholdRunVariables,
)
from policyengine_simulation_persistence.tables import ReportRun, SimulationRun
from policyengine_simulation_persistence.worker_stores.report_run_store import (
    ACTIVE_STATUSES,
    ReportRunStore,
    RunStatus,
    running_under_call,
)

if TYPE_CHECKING:
    from collections.abc import Mapping
    from datetime import datetime
    from uuid import UUID

    from policyengine_simulation_persistence.worker_stores.report_run_store import (
        RunWrite,
    )


class HouseholdReportRunStore(ReportRunStore):
    """A report run store that also writes household runs and extra calculations."""

    def household_run_variables(
        self, simulation_run_id: UUID
    ) -> tuple[str, ...] | None:
        """Return the variables the household run records; None for every variable."""
        statement = select(HouseholdRunVariables.variables).where(
            HouseholdRunVariables.simulation_run_id == simulation_run_id
        )
        with self.sessions.transaction("household_run_variables") as session:
            recorded = session.execute(statement).scalar_one_or_none()
        return None if recorded is None else tuple(recorded)

    def claim_household_run_calculation(
        self,
        calculation_id: UUID,
        *,
        modal_call_id: str,
        claimed_at: datetime,
    ) -> RunWrite:
        """Mark the extra calculation running under the worker's ``modal_call_id``.

        A pending or running calculation is claimed while it records no call
        or this call, as a cliff result is. Raises LookupError when it does
        not exist.
        """
        statement = (
            update(HouseholdRunCalculation)
            .where(
                HouseholdRunCalculation.id == calculation_id,
                HouseholdRunCalculation.status.in_(ACTIVE_STATUSES),
                or_(
                    HouseholdRunCalculation.modal_call_id.is_(None),
                    HouseholdRunCalculation.modal_call_id == modal_call_id,
                ),
            )
            .values(
                status=RunStatus.RUNNING.value,
                modal_call_id=modal_call_id,
                started_at=func.coalesce(
                    HouseholdRunCalculation.started_at, claimed_at
                ),
                updated_at=claimed_at,
            )
        )
        return self._write(
            HouseholdRunCalculation,
            calculation_id,
            statement,
            "claim_household_run_calculation",
        )

    def complete_household_run_calculation(
        self,
        calculation_id: UUID,
        *,
        modal_call_id: str,
        result: Mapping[str, Any],
        completed_at: datetime,
    ) -> RunWrite:
        """Record the calculated household; mark it succeeded under this call.

        ``result`` is the calculation's ``HouseholdExecutionResult`` as JSON.
        """
        statement = (
            update(HouseholdRunCalculation)
            .where(
                HouseholdRunCalculation.id == calculation_id,
                running_under_call(HouseholdRunCalculation, modal_call_id),
            )
            .values(
                status=RunStatus.SUCCEEDED.value,
                result=dict(result),
                error_message=None,
                completed_at=completed_at,
                updated_at=completed_at,
            )
        )
        return self._write(
            HouseholdRunCalculation,
            calculation_id,
            statement,
            "complete_household_run_calculation",
        )

    def fail_household_run_calculation(
        self,
        calculation_id: UUID,
        *,
        modal_call_id: str,
        error_message: str,
        failed_at: datetime,
    ) -> RunWrite:
        """Mark the extra calculation failed while ``modal_call_id`` holds it."""
        statement = (
            update(HouseholdRunCalculation)
            .where(
                HouseholdRunCalculation.id == calculation_id,
                running_under_call(HouseholdRunCalculation, modal_call_id),
            )
            .values(
                status=RunStatus.FAILED.value,
                error_message=error_message,
                completed_at=failed_at,
                updated_at=failed_at,
            )
        )
        return self._write(
            HouseholdRunCalculation,
            calculation_id,
            statement,
            "fail_household_run_calculation",
        )

    def household_report_simulation_runs(
        self, report_run_id: UUID
    ) -> tuple[UUID, UUID | None]:
        """Return the baseline and reform simulation runs the report run names.

        The reform's is None for a report of the baseline alone. Raises
        LookupError when the report run does not exist.
        """
        statement = select(
            ReportRun.baseline_simulation_run_id,
            ReportRun.reform_simulation_run_id,
        ).where(ReportRun.id == report_run_id)
        with self.sessions.transaction("household_report_simulation_runs") as session:
            named = session.execute(statement).one_or_none()
        if named is None:
            msg = f"report run {report_run_id} does not exist"
            raise LookupError(msg)
        return named.baseline_simulation_run_id, named.reform_simulation_run_id

    def complete_household_simulation_run(
        self,
        simulation_run_id: UUID,
        *,
        modal_call_id: str,
        household_result: Mapping[str, Any],
        completed_at: datetime,
    ) -> RunWrite:
        """Mark the run succeeded with its household while this call holds it.

        ``household_result`` is the calculation's ``HouseholdExecutionResult``
        as JSON.
        """
        statement = (
            update(SimulationRun)
            .where(
                SimulationRun.id == simulation_run_id,
                running_under_call(SimulationRun, modal_call_id),
            )
            .values(
                status=RunStatus.SUCCEEDED.value,
                household_result=dict(household_result),
                error_message=None,
                completed_at=completed_at,
                updated_at=completed_at,
            )
        )
        return self._write(
            SimulationRun,
            simulation_run_id,
            statement,
            "complete_household_simulation_run",
        )

    def fail_household_simulation_run(
        self,
        simulation_run_id: UUID,
        *,
        modal_call_id: str,
        error_message: str,
        failed_at: datetime,
        household_result: Mapping[str, Any] | None = None,
    ) -> RunWrite:
        """Mark the run failed while this call holds it.

        ``household_result`` is the calculation's
        ``HouseholdExecutionFailure`` as JSON, or None, stored as SQL NULL,
        for a failure outside the calculation.
        """
        statement = (
            update(SimulationRun)
            .where(
                SimulationRun.id == simulation_run_id,
                running_under_call(SimulationRun, modal_call_id),
            )
            .values(
                status=RunStatus.FAILED.value,
                household_result=(
                    None if household_result is None else dict(household_result)
                ),
                error_message=error_message,
                completed_at=failed_at,
                updated_at=failed_at,
            )
        )
        return self._write(
            SimulationRun,
            simulation_run_id,
            statement,
            "fail_household_simulation_run",
        )

    def complete_household_report_run(
        self,
        report_run_id: UUID,
        *,
        modal_call_id: str,
        completed_at: datetime,
    ) -> RunWrite:
        """Mark the household report run succeeded while this call holds it.

        A household report run has no results of its own: each simulation
        run holds its calculated household.
        """
        statement = (
            update(ReportRun)
            .where(
                ReportRun.id == report_run_id,
                running_under_call(ReportRun, modal_call_id),
            )
            .values(
                status=RunStatus.SUCCEEDED.value,
                error_message=None,
                completed_at=completed_at,
                updated_at=completed_at,
            )
        )
        return self._write(
            ReportRun, report_run_id, statement, "complete_household_report_run"
        )
