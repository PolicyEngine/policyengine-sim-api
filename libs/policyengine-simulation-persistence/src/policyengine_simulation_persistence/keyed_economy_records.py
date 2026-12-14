"""Find an economy report or simulation by key, with its run, or create them.

Identical requests, together or apart, end on the same simulation, report
and run rows (C1 · 24), and only the request that inserted a run starts its
Modal call. A report's create runs, in one transaction:

1. each side's simulation by its key (``definition_keys``), in key order,
   so two transactions never wait for each other in opposite orders; two
   sides with one key name one simulation;
2. the report by its key;
3. the report's run on the request's versions that hasn't failed and wasn't
   forced, pending, running or succeeded: when there is one, the request
   joins it, with the simulation runs it names, and inserts nothing more;
4. otherwise, inside a savepoint, each distinct simulation's run on those
   versions, catalog version and year that hasn't failed and wasn't forced,
   found or inserted in simulation ID order, then the report run naming
   them. A report run another request inserted after step 3 is joined, and
   the savepoint takes back this request's simulation runs;
5. for a request asking for cliffs, the cliff calculation of each
   simulation run the report run it ended on names, found or inserted
   (``find_or_insert_report_run_cliffs``, which a re-run uses too), so they
   are written with the report run or not at all.

Every simulation run counts whatever report first calculated it, pending,
running or succeeded: its stored plan no longer depends on the report
(answer 4), and a coordinator waits for a run another report run is
calculating (answer 5). Each lookup is ``shared_rows``'. A standalone
simulation is found or created by its key, with its run, the same way.
Rows keep random IDs (answer 1c): the IDs a request proposes are used only
for the rows it inserts.

Steps 1 and 2 are also a create of their own, with no run
(``find_or_create_economy_report_without_run``): API v1's one-time
migration creates its reports this way (D4 · 0), and a report's first run
is created later, by a create with a run or a re-run, on the same rows.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Final, Literal

from policyengine_simulation_persistence.definition_keys import KEY_VERSION
from policyengine_simulation_persistence.economy_run_records import (
    BUDGET_WINDOW_REPORT_TYPE,
    ECONOMY_REPORT_TYPE,
    references_checked,
    simulation_run_row,
)
from policyengine_simulation_persistence.shared_rows import (
    FoundReportRun,
    FoundSimulationRun,
    find_joinable_report_run,
    find_or_insert_report,
    find_or_insert_report_run,
    find_or_insert_side_cliffs,
    find_or_insert_simulation,
    find_or_insert_simulation_run,
    find_or_insert_simulation_runs,
)
from policyengine_simulation_persistence.tables import (
    ReportRunStatus,
    SimulationType,
)

if TYPE_CHECKING:
    from collections.abc import Mapping
    from uuid import UUID

    from sqlalchemy.orm import Session

    from policyengine_simulation_persistence.definition_keys import (
        EconomyReportDefinition,
        EconomySimulationDefinition,
    )
    from policyengine_simulation_persistence.economy_run_records import (
        EconomyPopulation,
        RunVersions,
    )
    from policyengine_simulation_persistence.shared_rows import (
        FoundCliffs,
        FoundRow,
        ProposedCliffs,
    )

# A report's two sides, the baseline first.
type Side = Literal["baseline", "reform"]
REPORT_SIDES: Final[tuple[Side, Side]] = ("baseline", "reform")


@dataclass(frozen=True)
class ProposedSide:
    """The IDs a side's simulation and run get if this request inserts them."""

    simulation_id: UUID
    simulation_run_id: UUID


@dataclass(frozen=True)
class KeyedEconomyReportWithoutRun:
    """An economy report and its sides' simulations, found by key or created.

    It is a create with no run (D4 · 0). Each side's simulation ID is the
    one its simulation gets if this request inserts it; ``population`` and
    ``inputs`` are as ``KeyedEconomyReport`` describes them.
    """

    definition: EconomyReportDefinition
    report_id: UUID
    baseline_simulation_id: UUID
    reform_simulation_id: UUID
    tax_benefit_model_id: UUID
    population: EconomyPopulation
    inputs: dict[str, Any]


@dataclass(frozen=True)
class FoundReportWithoutRun:
    """The report and its sides' simulations a create without a run ended on.

    ``reform_simulation_id`` is None only for a household report of the
    baseline alone.
    """

    report_id: UUID
    report_inserted: bool
    baseline_simulation_id: UUID
    reform_simulation_id: UUID | None


@dataclass(frozen=True)
class KeyedEconomyReport:
    """An economy report a request names, found by key or created with its run.

    ``population`` is what its simulations' runs calculate on now: the
    request's catalog version's rows with the definition's dataset name and
    region code. ``inputs`` is what ``reports.inputs`` stores: the SPM
    selection when the request gave one, and no other option (answer 4).
    ``cliffs``, set when the request asks for cliffs, proposes its sides'
    cliff calculations' IDs; it is never stored (answer 4b).
    """

    definition: EconomyReportDefinition
    report_id: UUID
    run_id: UUID
    baseline: ProposedSide
    reform: ProposedSide
    tax_benefit_model_id: UUID
    population: EconomyPopulation
    versions: RunVersions
    inputs: dict[str, Any]
    cliffs: ProposedCliffs | None = None

    @property
    def without_run(self) -> KeyedEconomyReportWithoutRun:
        """Return the report and its simulations this request names, with no run."""
        return KeyedEconomyReportWithoutRun(
            definition=self.definition,
            report_id=self.report_id,
            baseline_simulation_id=self.baseline.simulation_id,
            reform_simulation_id=self.reform.simulation_id,
            tax_benefit_model_id=self.tax_benefit_model_id,
            population=self.population,
            inputs=self.inputs,
        )


@dataclass(frozen=True)
class FoundSide:
    """A report run's side: its simulation and run, and who inserted the run."""

    simulation_id: UUID
    simulation_run_id: UUID
    run_inserted: bool

    @property
    def reused(self) -> bool:
        """Whether the run is one this request didn't insert, as answers say."""
        return not self.run_inserted


@dataclass(frozen=True)
class FoundEconomyReport:
    """The report and run a request ended on, and what it inserted itself."""

    report_id: UUID
    report_inserted: bool
    run: FoundReportRun
    baseline: FoundSide
    reform: FoundSide
    # Each side's run's cliff calculation, when the request asked for cliffs.
    cliffs: FoundCliffs | None = None


@dataclass(frozen=True)
class KeyedEconomySimulation:
    """A standalone economy simulation, found by key or created with its run."""

    definition: EconomySimulationDefinition
    simulation_id: UUID
    run_id: UUID
    population: EconomyPopulation
    versions: RunVersions


@dataclass(frozen=True)
class FoundEconomySimulation:
    """The simulation and run a request ended on, and what it inserted."""

    simulation_id: UUID
    simulation_inserted: bool
    run: FoundSimulationRun


def find_or_create_economy_report(
    session: Session, request: KeyedEconomyReport
) -> FoundEconomyReport:
    """Find the report the request names, and its run, or create them.

    Raise EconomyRecordReferenceError when the database refuses a row an
    insert names, and SharedRowNotSettledError when a run keeps failing
    between a lookup's insert and its read; either ends the caller's
    transaction, or its savepoint.
    """
    with references_checked():
        report, simulation_ids = _find_or_insert_report_rows(
            session, request.without_run
        )
        return _find_or_create_report_run(session, request, report, simulation_ids)


def _find_or_create_report_run(
    session: Session,
    request: KeyedEconomyReport,
    report: FoundRow,
    simulation_ids: dict[Side, UUID],
) -> FoundEconomyReport:
    """Join the report's run on the request's versions, or create it on its sides.

    Steps 3 to 5 of a create (the module's), after its report and
    simulations were found or inserted.
    """
    versions = request.versions
    joined = find_joinable_report_run(
        session,
        report_id=report.id,
        country_package_version=versions.country_package_version,
        policyengine_version=versions.policyengine_version,
    )
    if joined is not None:
        return _with_cliffs(
            session,
            _found(report.id, report.inserted, joined, simulation_ids, set()),
            request.cliffs,
        )
    proposed = {"baseline": request.baseline, "reform": request.reform}
    run, runs = find_or_insert_report_run_on_sides(
        session,
        _report_run_row(request, report.id),
        {
            side: simulation_run_row(
                run_id=proposed[side].simulation_run_id,
                simulation_id=simulation_ids[side],
                population=request.population,
                versions=request.versions,
            )
            for side in REPORT_SIDES
        },
    )
    inserted = {found.id for found in runs.values() if found.inserted}
    return _with_cliffs(
        session,
        _found(report.id, report.inserted, run, simulation_ids, inserted),
        request.cliffs,
    )


def find_or_create_economy_report_without_run(
    session: Session, request: KeyedEconomyReportWithoutRun
) -> FoundReportWithoutRun:
    """Find the report the request names, and its sides' simulations, or create them.

    Steps 1 and 2 of a create (the module's), with no run: a report found
    keeps whatever runs it has, and a report created has none. Raise as
    ``find_or_create_economy_report`` does.
    """
    with references_checked():
        report, simulation_ids = _find_or_insert_report_rows(session, request)
    return FoundReportWithoutRun(
        report_id=report.id,
        report_inserted=report.inserted,
        baseline_simulation_id=simulation_ids["baseline"],
        reform_simulation_id=simulation_ids["reform"],
    )


def _find_or_insert_report_rows(
    session: Session, request: KeyedEconomyReportWithoutRun
) -> tuple[FoundRow, dict[Side, UUID]]:
    """Return the report and each side's simulation, found by key or inserted."""
    simulation_ids = _find_or_insert_simulations(session, request)
    report = find_or_insert_report(
        session,
        economy_report_row(
            request.definition,
            report_id=request.report_id,
            tax_benefit_model_id=request.tax_benefit_model_id,
            population=request.population,
            inputs=request.inputs,
            simulation_ids=simulation_ids,
        ),
    )
    return report, simulation_ids


def _with_cliffs(
    session: Session, found: FoundEconomyReport, cliffs: ProposedCliffs | None
) -> FoundEconomyReport:
    """Return ``found`` with its sides' runs' cliff calculations, when asked."""
    if cliffs is None:
        return found
    return replace(
        found, cliffs=find_or_insert_report_run_cliffs(session, found.run, cliffs)
    )


def find_or_insert_report_run_cliffs(
    session: Session, run: FoundReportRun, proposed: ProposedCliffs
) -> FoundCliffs:
    """Return the cliff calculation of each simulation run ``run`` names.

    A request asking for cliffs calls it, for a create or a re-run, in the
    transaction that settled ``run``, joined or created, so the calculations
    are written with it or not at all. Raise EconomyRecordReferenceError
    when the database refuses a run a calculation names, and ValueError for
    a report run with no reform run, which no economy report has.
    """
    if run.reform_simulation_run_id is None:
        msg = f"report run {run.id} of an economy report names no reform run"
        raise ValueError(msg)
    with references_checked():
        return find_or_insert_side_cliffs(
            session,
            proposed,
            baseline_simulation_run_id=run.baseline_simulation_run_id,
            reform_simulation_run_id=run.reform_simulation_run_id,
        )


def find_or_create_economy_simulation(
    session: Session, request: KeyedEconomySimulation
) -> FoundEconomySimulation:
    """Find the simulation the request names, and its run, or create them.

    Raise as ``find_or_create_economy_report`` does.
    """
    with references_checked():
        simulation = find_or_insert_simulation(
            session,
            economy_simulation_row(
                request.definition, request.simulation_id, request.population
            ),
        )
        run = find_or_insert_simulation_run(
            session,
            simulation_run_row(
                run_id=request.run_id,
                simulation_id=simulation.id,
                population=request.population,
                versions=request.versions,
            ),
        )
    return FoundEconomySimulation(
        simulation_id=simulation.id,
        simulation_inserted=simulation.inserted,
        run=run,
    )


def _find_or_insert_simulations(
    session: Session, request: KeyedEconomyReportWithoutRun
) -> dict[Side, UUID]:
    """Return each side's simulation ID, found by key or inserted, in key order."""
    proposed = {
        "baseline": request.baseline_simulation_id,
        "reform": request.reform_simulation_id,
    }
    by_key: dict[str, list[Side]] = {}
    for side in REPORT_SIDES:
        key = request.definition.simulation(side).definition_key
        by_key.setdefault(key, []).append(side)
    simulation_ids: dict[Side, UUID] = {}
    for key in sorted(by_key):
        sides = by_key[key]
        found = find_or_insert_simulation(
            session,
            economy_simulation_row(
                request.definition.simulation(sides[0]),
                proposed[sides[0]],
                request.population,
            ),
        )
        for side in sides:
            simulation_ids[side] = found.id
    return simulation_ids


def find_or_insert_report_run_on_sides(
    session: Session,
    report_run_row: Mapping[str, Any],
    side_rows: Mapping[Side, Mapping[str, Any]],
) -> tuple[FoundReportRun, dict[Side, FoundSimulationRun]]:
    """Find or insert each side's run, then the report run naming them.

    ``report_run_row`` is the report run as inserted, without its sides'
    runs, and ``side_rows`` each side's run (``find_or_insert_side_runs``).
    It runs in a savepoint: a report run another request inserted after the
    caller looked for one is joined instead, and the savepoint takes back
    this call's simulation runs. Return the report run, and each side's run
    with whether this call inserted it; after a lost race nothing this call
    inserted is kept, so no side run is returned (the joined report run
    names its own).
    """
    savepoint = session.begin_nested()
    try:
        runs = find_or_insert_side_runs(session, side_rows)
        reform = runs.get("reform")
        run = find_or_insert_report_run(
            session,
            {
                **report_run_row,
                "baseline_simulation_run_id": runs["baseline"].id,
                "reform_simulation_run_id": None if reform is None else reform.id,
            },
        )
    except BaseException:
        savepoint.rollback()
        raise
    if not run.inserted:
        savepoint.rollback()
        return run, {}
    savepoint.commit()
    return run, runs


def find_or_insert_side_runs(
    session: Session, side_rows: Mapping[Side, Mapping[str, Any]]
) -> dict[Side, FoundSimulationRun]:
    """Return each side's run of its simulation, found or inserted.

    ``side_rows`` holds each side's run as it would be inserted, with the
    ID the side proposes: an economy run (``simulation_run_row``) or a
    household one (``household_simulation_run_row``); a household report
    of the baseline alone has no reform. Each distinct simulation's run on
    the row's year, catalog version and versions that hasn't failed and
    wasn't forced is found, or inserted, in simulation ID order
    (``find_or_insert_simulation_runs``). One simulation on both sides gets
    one run, with the baseline's proposed ID. Keyed reports' creates and
    unforced re-runs name their sides' runs this way.
    """
    rows = {
        side_rows[side]["simulation_id"]: side_rows[side]
        # The reform first, so one simulation on both sides keeps the
        # baseline's proposed ID.
        for side in reversed(REPORT_SIDES)
        if side in side_rows
    }
    found = find_or_insert_simulation_runs(session, rows)
    return {side: found[row["simulation_id"]] for side, row in side_rows.items()}


def economy_simulation_row(
    definition: EconomySimulationDefinition,
    simulation_id: UUID,
    population: EconomyPopulation,
) -> dict[str, Any]:
    """Return a keyed economy simulation as inserted, on ``population``'s rows."""
    return {
        "id": simulation_id,
        "simulation_type": SimulationType.ECONOMY,
        "dataset_id": population.dataset_id,
        "household_id": None,
        "policy_id": definition.choice.policy_id,
        "dynamic_id": definition.choice.dynamic_id,
        "tax_benefit_model_version_id": population.tax_benefit_model_version_id,
        "region_id": population.region_id,
        "year": definition.year,
        "key_version": KEY_VERSION,
        "definition_key": definition.definition_key,
    }


def economy_report_row(  # noqa: PLR0913  # the definition, then each column it doesn't name
    definition: EconomyReportDefinition,
    *,
    report_id: UUID,
    tax_benefit_model_id: UUID,
    population: EconomyPopulation,
    inputs: dict[str, Any],
    simulation_ids: Mapping[Side, UUID],
) -> dict[str, Any]:
    """Return a keyed economy report or budget window as inserted.

    It names its sides' simulations (a window's first year's), on
    ``population``'s catalog rows (a window's first year's). Its ``type`` is
    ``budget_window`` when the definition has a window size, and ``economy``
    otherwise; the definition key hashes ``economy`` for both.
    """
    report_type = (
        ECONOMY_REPORT_TYPE
        if definition.budget_window_size is None
        else BUDGET_WINDOW_REPORT_TYPE
    )
    return {
        "id": report_id,
        "country": definition.country,
        "type": report_type,
        "tax_benefit_model_id": tax_benefit_model_id,
        "policy_id": definition.reform.policy_id,
        "baseline_simulation_id": simulation_ids["baseline"],
        "reform_simulation_id": simulation_ids["reform"],
        "household_id": None,
        "dataset_id": population.dataset_id,
        "region_id": population.region_id,
        "year": definition.year,
        "budget_window_size": definition.budget_window_size,
        "inputs": inputs,
        "key_version": KEY_VERSION,
        "definition_key": definition.definition_key,
        "dataset_independent_key": definition.dataset_independent_key,
    }


def _report_run_row(request: KeyedEconomyReport, report_id: UUID) -> dict[str, Any]:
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
) -> FoundEconomyReport:
    """Return what the request ended on, with each side's simulation and run."""
    reform_run_id = run.reform_simulation_run_id
    if reform_run_id is None:
        msg = f"report run {run.id} of an economy report names no reform run"
        raise ValueError(msg)
    run_ids = {"baseline": run.baseline_simulation_run_id, "reform": reform_run_id}
    sides = {
        side: FoundSide(
            simulation_id=simulation_ids[side],
            simulation_run_id=run_ids[side],
            run_inserted=run_ids[side] in inserted_run_ids,
        )
        for side in REPORT_SIDES
    }
    return FoundEconomyReport(
        report_id=report_id,
        report_inserted=report_inserted,
        run=run,
        baseline=sides["baseline"],
        reform=sides["reform"],
    )
