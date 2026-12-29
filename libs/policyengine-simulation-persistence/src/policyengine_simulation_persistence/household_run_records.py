"""The variables a household report's runs calculate, and their extra calculations.

A household report's create or re-run may list the variables its runs
calculate. Each simulation run it inserts records the list, sorted, in
``household_run_variables`` (``record_household_run_variables``), in the
transaction that inserted the run; a run it joins keeps its own list, and a
run with none calculates every variable. Identical requests share runs, so
the household function calculates a run with the list it records.

An extra calculation of a household run calculates other variables, or the
household across axes, under the run's household, policy, dynamic, year and
versions (``household_run_calculations``). A request finds each run's
calculation of the same variables and axes that hasn't failed, or inserts
one pending with no Modal call (``find_or_insert_household_run_calculations``),
by a key of the two (``household_calculation_key``); the service then starts
one household function call for each it inserted. ``read_report_run`` reads
the report run the calculations are of.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

from sqlalchemy import insert, select
from sqlalchemy.orm import aliased

from policyengine_simulation_persistence.economy_run_records import RunVersions
from policyengine_simulation_persistence.household_run_tables import (
    HouseholdRunVariables,
)
from policyengine_simulation_persistence.shared_rows import (
    find_or_insert_household_run_calculation,
)
from policyengine_simulation_persistence.tables import (
    ReportRun,
    ReportRunStatus,
    SimulationRun,
    SimulationStatus,
    SimulationType,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from uuid import UUID

    from sqlalchemy.orm import Session

# A request finds only calculations stored with this number. Raise it for a new
# format of ``household_calculation_key``, and for a release that changes results
# on the same model version, so that stored ones are calculated again. 2 has the
# format of 1; US marginal tax rates began to count the pay that the model moves.
HOUSEHOLD_CALCULATION_KEY_VERSION: Final = 2


def recorded_variables(variables: Sequence[str]) -> list[str]:
    """Return a list of variables as a row records it: sorted, each name once."""
    return sorted(set(variables))


def record_household_run_variables(
    session: Session, runs: Mapping[UUID, UUID], variables: Sequence[str]
) -> None:
    """Record ``variables``, sorted, as what each run in ``runs`` calculates.

    ``runs`` maps each household simulation run this transaction inserted to
    its simulation. The rows are inserted in run ID order.
    """
    if not runs:
        return
    listed = recorded_variables(variables)
    session.execute(
        insert(HouseholdRunVariables),
        [
            {
                "simulation_run_id": run_id,
                "simulation_id": runs[run_id],
                "simulation_type": SimulationType.HOUSEHOLD,
                "variables": listed,
            }
            for run_id in sorted(runs)
        ],
    )


def household_calculation_key(
    variables: Sequence[str], axes: Sequence[Any] | None
) -> str:
    """Return the key of an extra calculation of these variables and axes.

    It is the SHA-256, in lowercase hexadecimal, of the two as canonical
    JSON, the variables sorted and each named once (format
    ``HOUSEHOLD_CALCULATION_KEY_VERSION``).
    """
    canonical = json.dumps(
        {"axes": axes, "variables": recorded_variables(variables)},
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode()).hexdigest()


@dataclass(frozen=True)
class NewHouseholdRunCalculation:
    """An extra calculation of a household run a request proposes.

    ``id`` is used only if the request inserts it. ``axes`` is the
    household contract's axes as JSON, or None for the household as stored.
    """

    id: UUID
    simulation_run_id: UUID
    simulation_id: UUID
    variables: Sequence[str]
    axes: list[Any] | None


@dataclass(frozen=True)
class FoundHouseholdRunCalculation:
    """A household run's extra calculation a lookup found or inserted."""

    id: UUID
    simulation_run_id: UUID
    inserted: bool
    status: SimulationStatus


def find_or_insert_household_run_calculations(
    session: Session, proposed: Sequence[NewHouseholdRunCalculation]
) -> dict[UUID, FoundHouseholdRunCalculation]:
    """Return each run's extra calculation of its request, inserting those it lacks.

    A run's calculation of the same variables and axes that hasn't failed,
    pending, running or succeeded, is found; otherwise the proposed one is
    inserted pending with no Modal call. A failed one never counts. The
    lookups go in simulation run ID order, so two transactions never wait
    for each other in opposite orders. Return the calculations by simulation
    run ID; ``proposed`` names each run once.
    """
    by_run = {calculation.simulation_run_id: calculation for calculation in proposed}
    if len(by_run) != len(proposed):
        msg = "a request proposes one extra calculation per simulation run"
        raise ValueError(msg)
    found: dict[UUID, FoundHouseholdRunCalculation] = {}
    for simulation_run_id in sorted(by_run):
        calculation = by_run[simulation_run_id]
        row_id, inserted, status = find_or_insert_household_run_calculation(
            session,
            {
                "id": calculation.id,
                "simulation_run_id": simulation_run_id,
                "simulation_id": calculation.simulation_id,
                "simulation_type": SimulationType.HOUSEHOLD,
                "variables": recorded_variables(calculation.variables),
                "axes": calculation.axes,
                "key_version": HOUSEHOLD_CALCULATION_KEY_VERSION,
                "calculation_key": household_calculation_key(
                    calculation.variables, calculation.axes
                ),
                "status": SimulationStatus.PENDING,
                "modal_call_id": None,
            },
        )
        found[simulation_run_id] = FoundHouseholdRunCalculation(
            id=row_id,
            simulation_run_id=simulation_run_id,
            inserted=inserted,
            status=status,
        )
    return found


@dataclass(frozen=True)
class SideRun:
    """A report side's simulation and the simulation run a report run names."""

    simulation_id: UUID
    simulation_run_id: UUID


@dataclass(frozen=True)
class StoredReportRun:
    """A stored report run, its versions and each side's simulation run.

    ``reform`` is None for a report of the baseline alone, and ``baseline``
    for a run that names no baseline run.
    """

    id: UUID
    report_id: UUID
    status: ReportRunStatus
    versions: RunVersions
    baseline: SideRun | None
    reform: SideRun | None


def read_report_run(
    session: Session, *, report_id: UUID, report_run_id: UUID
) -> StoredReportRun | None:
    """Return the report's run ``report_run_id``, or None when the report has none."""
    baseline = aliased(SimulationRun, name="baseline_run")
    reform = aliased(SimulationRun, name="reform_run")
    row = session.execute(
        select(
            ReportRun.id,
            ReportRun.report_id,
            ReportRun.status,
            ReportRun.country_package_version,
            ReportRun.policyengine_version,
            baseline.id.label("baseline_run_id"),
            baseline.simulation_id.label("baseline_simulation_id"),
            reform.id.label("reform_run_id"),
            reform.simulation_id.label("reform_simulation_id"),
        )
        .outerjoin(baseline, baseline.id == ReportRun.baseline_simulation_run_id)
        .outerjoin(reform, reform.id == ReportRun.reform_simulation_run_id)
        .where(ReportRun.id == report_run_id, ReportRun.report_id == report_id)
    ).one_or_none()
    if row is None:
        return None
    return StoredReportRun(
        id=row.id,
        report_id=row.report_id,
        status=ReportRunStatus(row.status),
        versions=RunVersions(
            country_package_version=row.country_package_version,
            policyengine_version=row.policyengine_version,
        ),
        baseline=_side_run(row.baseline_simulation_id, row.baseline_run_id),
        reform=_side_run(row.reform_simulation_id, row.reform_run_id),
    )


def _side_run(simulation_id: UUID | None, run_id: UUID | None) -> SideRun | None:
    if simulation_id is None or run_id is None:
        return None
    return SideRun(simulation_id=simulation_id, simulation_run_id=run_id)


__all__ = [
    "HOUSEHOLD_CALCULATION_KEY_VERSION",
    "FoundHouseholdRunCalculation",
    "NewHouseholdRunCalculation",
    "SideRun",
    "StoredReportRun",
    "find_or_insert_household_run_calculations",
    "household_calculation_key",
    "read_report_run",
    "record_household_run_variables",
    "recorded_variables",
]
