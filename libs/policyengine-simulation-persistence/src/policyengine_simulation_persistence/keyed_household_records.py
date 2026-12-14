"""Find a household report by key, with its run, or create them (answer 8).

Identical household report requests, together or apart, end on the same
simulation, report and run rows, as economy ones do
(``keyed_economy_records``), and only the request that inserted a report
run starts its household function call. A report's create runs, in one
transaction:

1. each side's household simulation by its key (``definition_keys``), in
   key order; two sides with one key name one simulation;
2. the report by its key;
3. the report's run on the request's versions that hasn't failed and wasn't
   forced, pending, running or succeeded: when there is one, the request
   joins it, with the simulation runs it names, and inserts nothing more;
4. otherwise, inside a savepoint, each distinct simulation's run on those
   versions, catalog version and year that hasn't failed and wasn't forced,
   found or inserted, then the report run naming them
   (``find_or_insert_report_run_on_sides``). A report run another request
   inserted after step 3 is joined, and the savepoint takes back this
   request's simulation runs;
5. for a request listing the variables to calculate, each simulation run it
   inserted records the list (``record_household_run_variables``). A run it
   joined keeps its own.

A household simulation run may be another report run's, pending, running
or succeeded: the household function waits for a run another call holds
(C1 · 26). A report of the baseline alone has no reform side. Rows keep
random IDs: the IDs a request proposes are used only for the rows it
inserts.

Steps 1 and 2 are also a create of their own, with no run
(``find_or_create_household_report_without_run``, D4 · 0), as an economy
report's are.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from policyengine_simulation_persistence.definition_keys import KEY_VERSION
from policyengine_simulation_persistence.economy_run_records import (
    references_checked,
)
from policyengine_simulation_persistence.household_report_records import (
    HOUSEHOLD_REPORT_TYPE,
    household_simulation_run_row,
)
from policyengine_simulation_persistence.household_run_records import (
    record_household_run_variables,
)
from policyengine_simulation_persistence.keyed_economy_records import (
    FoundReportWithoutRun,
    FoundSide,
    ProposedSide,
    Side,
    find_or_insert_report_run_on_sides,
)
from policyengine_simulation_persistence.shared_rows import (
    FoundReportRun,
    find_joinable_report_run,
    find_or_insert_report,
    find_or_insert_simulation,
)
from policyengine_simulation_persistence.tables import (
    ReportRunStatus,
    SimulationType,
)

if TYPE_CHECKING:
    from uuid import UUID

    from sqlalchemy.orm import Session

    from policyengine_simulation_persistence.definition_keys import (
        HouseholdReportDefinition,
    )
    from policyengine_simulation_persistence.economy_run_records import RunVersions
    from policyengine_simulation_persistence.shared_rows import FoundRow


def _check_reform_side(
    definition: HouseholdReportDefinition, reform_proposed: ProposedSide | UUID | None
) -> None:
    """Refuse a reform side for a report without a reform, or none for one."""
    if (reform_proposed is None) != (definition.reform is None):
        msg = "a household report proposes a reform side exactly when it has one"
        raise ValueError(msg)


@dataclass(frozen=True)
class KeyedHouseholdReportWithoutRun:
    """A household report and its sides' simulations, found by key or created.

    It is a create with no run (D4 · 0). Each side's simulation ID is the
    one its simulation gets if this request inserts it;
    ``reform_simulation_id`` is None exactly when the definition has no
    reform. The simulations name the catalog version
    ``tax_benefit_model_version_id``.
    """

    definition: HouseholdReportDefinition
    report_id: UUID
    baseline_simulation_id: UUID
    reform_simulation_id: UUID | None
    tax_benefit_model_id: UUID
    tax_benefit_model_version_id: UUID

    def __post_init__(self) -> None:
        """Refuse a reform side for a report without a reform, or none for one."""
        _check_reform_side(self.definition, self.reform_simulation_id)

    @property
    def proposed_simulation_ids(self) -> dict[Side, UUID]:
        """Return each side the report calculates and the simulation ID it proposes."""
        sides: dict[Side, UUID] = {"baseline": self.baseline_simulation_id}
        if self.reform_simulation_id is not None:
            sides["reform"] = self.reform_simulation_id
        return sides


@dataclass(frozen=True)
class KeyedHouseholdReport:
    """A household report a request names, found by key or created with its run.

    ``reform`` is None exactly when the definition has no reform (a report
    of the baseline alone). The runs calculate on the catalog version
    ``tax_benefit_model_version_id``. ``variables`` lists the variables each
    simulation run the request inserts calculates, or is None for every
    variable; it is no part of the report's key.
    """

    definition: HouseholdReportDefinition
    report_id: UUID
    run_id: UUID
    baseline: ProposedSide
    reform: ProposedSide | None
    tax_benefit_model_id: UUID
    tax_benefit_model_version_id: UUID
    versions: RunVersions
    variables: tuple[str, ...] | None = None

    def __post_init__(self) -> None:
        """Refuse a reform side for a report without a reform, or none for one."""
        _check_reform_side(self.definition, self.reform)

    @property
    def without_run(self) -> KeyedHouseholdReportWithoutRun:
        """Return the report and its simulations this request names, with no run."""
        return KeyedHouseholdReportWithoutRun(
            definition=self.definition,
            report_id=self.report_id,
            baseline_simulation_id=self.baseline.simulation_id,
            reform_simulation_id=None
            if self.reform is None
            else self.reform.simulation_id,
            tax_benefit_model_id=self.tax_benefit_model_id,
            tax_benefit_model_version_id=self.tax_benefit_model_version_id,
        )

    @property
    def proposed_sides(self) -> dict[Side, ProposedSide]:
        """Return each side the report calculates and the IDs it proposes."""
        sides: dict[Side, ProposedSide] = {"baseline": self.baseline}
        if self.reform is not None:
            sides["reform"] = self.reform
        return sides


@dataclass(frozen=True)
class FoundHouseholdReport:
    """The household report and run a request ended on, and what it inserted.

    ``reform`` is None for a report of the baseline alone.
    """

    report_id: UUID
    report_inserted: bool
    run: FoundReportRun
    baseline: FoundSide
    reform: FoundSide | None


def find_or_create_household_report(
    session: Session, request: KeyedHouseholdReport
) -> FoundHouseholdReport:
    """Find the household report the request names, and its run, or create them.

    Raise EconomyRecordReferenceError when the database refuses a row an
    insert names, and SharedRowNotSettledError when a run keeps failing
    between a lookup's insert and its read; either ends the caller's
    transaction, or its savepoint.
    """
    with references_checked():
        report, simulation_ids = _find_or_insert_report_rows(
            session, request.without_run
        )
        versions = request.versions
        joined = find_joinable_report_run(
            session,
            report_id=report.id,
            country_package_version=versions.country_package_version,
            policyengine_version=versions.policyengine_version,
        )
        if joined is not None:
            return _found(report.id, report.inserted, joined, simulation_ids, set())
        run, runs = find_or_insert_report_run_on_sides(
            session,
            _report_run_row(request, report.id),
            {
                side: household_simulation_run_row(
                    run_id=proposed.simulation_run_id,
                    simulation_id=simulation_ids[side],
                    year=request.definition.year,
                    tax_benefit_model_version_id=request.tax_benefit_model_version_id,
                    versions=versions,
                )
                for side, proposed in request.proposed_sides.items()
            },
        )
        inserted = {found.id for found in runs.values() if found.inserted}
        if request.variables is not None:
            record_household_run_variables(
                session,
                {
                    found.id: simulation_ids[side]
                    for side, found in runs.items()
                    if found.inserted
                },
                request.variables,
            )
        return _found(report.id, report.inserted, run, simulation_ids, inserted)


def find_or_create_household_report_without_run(
    session: Session, request: KeyedHouseholdReportWithoutRun
) -> FoundReportWithoutRun:
    """Find the household report the request names, and its simulations, or create them.

    Steps 1 and 2 of a create (the module's), with no run: a report found
    keeps whatever runs it has, and a report created has none. Raise as
    ``find_or_create_household_report`` does.
    """
    with references_checked():
        report, simulation_ids = _find_or_insert_report_rows(session, request)
    return FoundReportWithoutRun(
        report_id=report.id,
        report_inserted=report.inserted,
        baseline_simulation_id=simulation_ids["baseline"],
        reform_simulation_id=simulation_ids.get("reform"),
    )


def _find_or_insert_report_rows(
    session: Session, request: KeyedHouseholdReportWithoutRun
) -> tuple[FoundRow, dict[Side, UUID]]:
    """Return the report and each side's simulation, found by key or inserted."""
    simulation_ids = _find_or_insert_simulations(session, request)
    report = find_or_insert_report(session, _report_row(request, simulation_ids))
    return report, simulation_ids


def _find_or_insert_simulations(
    session: Session, request: KeyedHouseholdReportWithoutRun
) -> dict[Side, UUID]:
    """Return each side's simulation ID, found by key or inserted, in key order."""
    definition = request.definition
    proposed = request.proposed_simulation_ids
    by_key: dict[str, list[Side]] = {}
    for side in proposed:
        by_key.setdefault(definition.simulation(side).definition_key, []).append(side)
    simulation_ids: dict[Side, UUID] = {}
    for key in sorted(by_key):
        sides = by_key[key]
        found = find_or_insert_simulation(
            session,
            _simulation_row(request, sides[0], proposed[sides[0]]),
        )
        for side in sides:
            simulation_ids[side] = found.id
    return simulation_ids


def _simulation_row(
    request: KeyedHouseholdReportWithoutRun, side: Side, simulation_id: UUID
) -> dict[str, Any]:
    """Return a side's keyed household simulation as inserted."""
    simulation = request.definition.simulation(side)
    return {
        "id": simulation_id,
        "simulation_type": SimulationType.HOUSEHOLD,
        "dataset_id": None,
        "household_id": simulation.household_id,
        "policy_id": simulation.choice.policy_id,
        "dynamic_id": simulation.choice.dynamic_id,
        "tax_benefit_model_version_id": request.tax_benefit_model_version_id,
        "region_id": None,
        "year": simulation.year,
        "key_version": KEY_VERSION,
        "definition_key": simulation.definition_key,
    }


def _report_row(
    request: KeyedHouseholdReportWithoutRun, simulation_ids: dict[Side, UUID]
) -> dict[str, Any]:
    """Return a keyed household report as inserted, naming its sides' simulations."""
    definition = request.definition
    reform = definition.reform
    return {
        "id": request.report_id,
        "country": definition.country,
        "type": HOUSEHOLD_REPORT_TYPE,
        "tax_benefit_model_id": request.tax_benefit_model_id,
        "policy_id": None if reform is None else reform.policy_id,
        "baseline_simulation_id": simulation_ids["baseline"],
        "reform_simulation_id": simulation_ids.get("reform"),
        "household_id": definition.household_id,
        "dataset_id": None,
        "region_id": None,
        "year": definition.year,
        "budget_window_size": None,
        # A household report has no options; the column holds an object.
        "inputs": {},
        "key_version": KEY_VERSION,
        "definition_key": definition.definition_key,
        "dataset_independent_key": definition.dataset_independent_key,
    }


def _report_run_row(request: KeyedHouseholdReport, report_id: UUID) -> dict[str, Any]:
    """Return the report's first run on these versions, without its sides' runs."""
    return {
        "id": request.run_id,
        "report_id": report_id,
        "budget_window_run_id": None,
        "year": None,
        "country_package_version": request.versions.country_package_version,
        "policyengine_version": request.versions.policyengine_version,
        "status": ReportRunStatus.PENDING,
        "modal_call_id": None,
    }


def _found(
    report_id: UUID,
    report_inserted: bool,  # noqa: FBT001  # the lookup's own flag, passed on
    run: FoundReportRun,
    simulation_ids: dict[Side, UUID],
    inserted_run_ids: set[UUID],
) -> FoundHouseholdReport:
    """Return what the request ended on, with each side's simulation and run."""
    run_ids: dict[Side, UUID | None] = {
        "baseline": run.baseline_simulation_run_id,
        "reform": run.reform_simulation_run_id,
    }
    sides: dict[Side, FoundSide] = {}
    for side, simulation_id in simulation_ids.items():
        run_id = run_ids[side]
        if run_id is None:
            msg = f"report run {run.id} of a household report names no {side} run"
            raise ValueError(msg)
        sides[side] = FoundSide(
            simulation_id=simulation_id,
            simulation_run_id=run_id,
            run_inserted=run_id in inserted_run_ids,
        )
    return FoundHouseholdReport(
        report_id=report_id,
        report_inserted=report_inserted,
        run=run,
        baseline=sides["baseline"],
        reform=sides.get("reform"),
    )
