"""The store of household runs' extra calculations, each operation its own transaction.

The Simulation Entrypoint starts an extra calculation of a household report
run in three steps, each its own transaction, with the household function's
calls started between them: it reads the report and the run together, finds
or inserts each side's calculation, then records the call on each it
inserted or fails it. ``HouseholdRunCalculationStore`` runs the reads and
writes of ``household_run_records`` and ``economy_run_records``' calculation
writes that way, as ``HouseholdReportStore`` does a household report's.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from policyengine_simulation_persistence.economy_run_records import (
    fail_unstarted_household_run_calculation,
    record_household_run_calculation_call,
    references_checked,
)
from policyengine_simulation_persistence.household_report_store import (
    HouseholdReportStore,
)
from policyengine_simulation_persistence.household_run_records import (
    find_or_insert_household_run_calculations,
    read_report_run,
)
from policyengine_simulation_persistence.rerun_definitions import (
    read_report_definition,
)

if TYPE_CHECKING:
    from collections.abc import Sequence
    from uuid import UUID

    from sqlalchemy.orm import Session

    from policyengine_simulation_persistence.household_run_records import (
        FoundHouseholdRunCalculation,
        NewHouseholdRunCalculation,
        StoredReportRun,
    )
    from policyengine_simulation_persistence.rerun_definitions import (
        ReportDefinition,
    )
    from policyengine_simulation_persistence.tables import SimulationStatus


@dataclass(frozen=True)
class ReportWithRun:
    """A stored report and one of its runs, read in one transaction.

    ``definition`` is None when there is no such report, and ``run`` is None
    then too, or when the report has no run of that ID.
    """

    definition: ReportDefinition | None
    run: StoredReportRun | None


class HouseholdRunCalculationStore(HouseholdReportStore):
    """Read household report runs and write their extra calculations."""

    def read_report_with_run(
        self, report_id: UUID, report_run_id: UUID
    ) -> ReportWithRun:
        """Return the stored report and its run ``report_run_id``, read together."""
        with self._transaction() as session:
            definition = read_report_definition(session, report_id)
            if definition is None:
                return ReportWithRun(definition=None, run=None)
            return ReportWithRun(
                definition=definition,
                run=read_report_run(
                    session, report_id=report_id, report_run_id=report_run_id
                ),
            )

    def find_or_create_calculations(
        self, proposed: Sequence[NewHouseholdRunCalculation]
    ) -> dict[UUID, FoundHouseholdRunCalculation]:
        """Find each run's calculation of its request, or insert it pending.

        See ``find_or_insert_household_run_calculations``. Raise
        EconomyRecordReferenceError when a run or its simulation was deleted
        since the read, SharedRowNotSettledError when a calculation keeps
        failing between a lookup's insert and its read, and
        EconomyRecordOutcomeUnknownError when the commit fails after the rows
        were inserted.
        """

        def insert_rows(session: Session) -> dict[UUID, FoundHouseholdRunCalculation]:
            with references_checked():
                return find_or_insert_household_run_calculations(session, proposed)

        return self._create(insert_rows)

    def record_calculation_call(
        self, calculation_id: UUID, modal_call_id: str
    ) -> SimulationStatus | None:
        """Record the calculation's call ID while it is pending with none."""
        with self._transaction() as session:
            return record_household_run_calculation_call(
                session,
                household_run_calculation_id=calculation_id,
                modal_call_id=modal_call_id,
            )

    def fail_unstarted_calculation(
        self, calculation_id: UUID, error_message: str
    ) -> bool:
        """Fail the calculation while it is pending with no call ID."""
        with self._transaction() as session:
            return fail_unstarted_household_run_calculation(
                session,
                household_run_calculation_id=calculation_id,
                error_message=error_message,
            )
