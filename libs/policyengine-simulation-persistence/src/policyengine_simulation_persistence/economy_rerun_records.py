"""The simulation service's reads and writes for re-running a report or simulation.

A re-run calculates a stored report or simulation again on the request's
versions, as a new run, and keeps every earlier run. The service:

- reads what the record calculates (``read_report_definition``,
  ``read_simulation_definition``): its country, year, region code, dataset
  name and each simulation's policy and dynamic, so the request's catalog
  version's rows with the same code and name can be found, or, for a
  record stored on its region's default dataset, that region's default
  dataset on the request's version (``rerun_dataset_name``);
- creates, in one transaction, the new run and each report side's run of
  its own simulation, all ``pending`` with no Modal call ID; an unforced
  economy or household report re-run's side joins its simulation's run on
  the request's versions instead, when there is one. A budget
  window's new run is a ``budget_window_runs``
  row with a report run per year, each year on the simulations its report
  run in the report's newest window run names. A household report's new
  run names runs of its own household simulations.

The record itself is never changed: the service may not update ``reports``
or ``simulations``, so a report keeps naming the simulations it was created
with, and each new run records the catalog version, dataset and region it
calculates on. A simulation's re-run, and an unforced economy or household
report's, joins the record's run that hasn't failed and wasn't forced on
the request's versions, pending, running or succeeded, rather than create
one (C1 · 24's answers 2, 3 and 8; ``shared_rows``): the simulation's run
on those versions, catalog version and year, or the report's run on those
versions. An unforced report re-run (economy, budget window or household)
takes a transaction-level advisory lock on the report's ID first, which
makes concurrent re-runs of one report wait for each other, as a row lock
on ``reports`` would need ``UPDATE`` on it; an unforced budget window's
re-run joins the window run on its versions the same way. A simulation's
re-run takes no lock.

A forced re-run (C1 · 24's answer 3) is an extra run instead: its report
run, or each year's report run of a budget window, and the simulation runs
it calculates are marked ``forced``, which API v1's one-unfailed-run
indexes leave out, so it is created beside any run on the same versions,
even one under way, and nothing ever joins it.

An economy report's re-run asking for cliffs also finds or inserts the cliff
calculation of each simulation run the report run it ended on names, in the
same transaction (``find_or_insert_report_run_cliffs``, answer 4b).

The service then starts and records the new run's call as it does a new
record's (``economy_run_records``).
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from sqlalchemy import func, insert, literal, select

from policyengine_simulation_persistence.budget_window_records import (
    check_window_years,
)
from policyengine_simulation_persistence.economy_run_records import (
    EconomyRecordReferenceError,
    insert_simulation_run,
    references_checked,
    simulation_run_row,
)
from policyengine_simulation_persistence.household_report_records import (
    household_simulation_run_row,
    insert_household_simulation_run,
)
from policyengine_simulation_persistence.household_run_records import (
    record_household_run_variables,
)
from policyengine_simulation_persistence.keyed_economy_records import (
    find_or_insert_report_run_cliffs,
    find_or_insert_report_run_on_sides,
)
from policyengine_simulation_persistence.keyed_window_records import (
    FoundBudgetWindow,
    WindowYearDefinition,
    WindowYearToInsert,
    insert_window_years,
    stored_window_years,
    window_run_row,
)
from policyengine_simulation_persistence.rerun_definitions import (
    RecordKind,
    ReportDefinition,
    SideDefinition,
    SimulationDefinition,
    read_report_definition,
    read_simulation_definition,
)
from policyengine_simulation_persistence.shared_rows import (
    FoundReportRun,
    FoundWindowRun,
    find_joinable_report_run,
    find_joinable_window_run,
    find_or_insert_simulation_run,
    find_or_insert_window_run,
)
from policyengine_simulation_persistence.tables import (
    BudgetWindowRun,
    ReportRun,
    ReportRunStatus,
    SimulationRun,
)

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator, Mapping
    from uuid import UUID

    from sqlalchemy.orm import InstrumentedAttribute, Session

    from policyengine_simulation_persistence.economy_run_records import (
        EconomyPopulation,
        RunVersions,
    )
    from policyengine_simulation_persistence.keyed_economy_records import Side
    from policyengine_simulation_persistence.shared_rows import (
        FoundCliffs,
        FoundSimulationRun,
        ProposedCliffs,
    )


@dataclass(frozen=True)
class RerunSide:
    """The simulation run one side of a report's or a window year's re-run names.

    The simulation is always the report's own. ``simulation_run_id`` is the
    run a forced re-run creates, pending, or the ID an unforced re-run's
    side proposes, used only if it inserts the run.
    """

    simulation_id: UUID
    simulation_run_id: UUID


@dataclass(frozen=True)
class NewReportRerun:
    """A stored report's new run, on the request's versions and catalog rows.

    Unforced, each side joins its simulation's run on the re-run's versions
    that hasn't failed and wasn't forced, or inserts one; a side's
    ``simulation_run_id`` is the ID it proposes, used only if it inserts the
    run. ``forced`` makes it a forced re-run's extra run, which inserts a
    new run of each side, marked forced.
    """

    report_id: UUID
    run_id: UUID
    population: EconomyPopulation
    versions: RunVersions
    baseline: RerunSide
    reform: RerunSide
    forced: bool = False

    @property
    def new_simulation_run_ids(self) -> tuple[UUID, ...]:
        """Return the IDs of the simulation runs a forced re-run creates.

        An unforced re-run's sides propose these IDs; each is used only for
        a run the re-run inserts.
        """
        return (self.baseline.simulation_run_id, self.reform.simulation_run_id)


@dataclass(frozen=True)
class FoundReportRerun:
    """The report run a re-run asking for cliffs ended on, and its runs' cliffs."""

    run: FoundReportRun
    cliffs: FoundCliffs


@dataclass(frozen=True)
class WindowRerunYear:
    """One year of a budget window's re-run: its report run and each side's run."""

    year: int
    report_run_id: UUID
    baseline: RerunSide
    reform: RerunSide


@dataclass(frozen=True)
class NewWindowRerun:
    """A stored budget window's new calculation, a report run per year.

    ``population`` is the first year's, on the request's catalog version;
    each year calculates on the same catalog version, region and dataset in
    its own year. ``recalculate`` records whether the re-run was forced: an
    extra window run on new runs of every year. Unforced, a keyed window's
    re-run joins its window run on the versions, or each year's sides join
    their simulations' runs; a side's ``simulation_run_id`` is the ID it
    proposes.
    """

    report_id: UUID
    window_run_id: UUID
    population: EconomyPopulation
    versions: RunVersions
    recalculate: bool
    years: tuple[WindowRerunYear, ...]

    def __post_init__(self) -> None:
        """Refuse years that aren't 1 to 75 in a row from the first."""
        check_window_years(self.population.year, [year.year for year in self.years])

    def population_in(self, year: int) -> EconomyPopulation:
        """Return what the window's simulations of ``year`` calculate on."""
        return replace(self.population, year=year)


@dataclass(frozen=True)
class HouseholdRerunSide:
    """One side of a household report's re-run: a new run of its own simulation."""

    simulation_id: UUID
    simulation_run_id: UUID


@dataclass(frozen=True)
class NewHouseholdReportRerun:
    """A stored household report's new run, on the request's catalog version.

    Unforced (a keyed report's re-run), each side joins its own household
    simulation's run in the report's ``year`` on the re-run's versions, or
    inserts one with the ID it proposes. ``forced`` makes it an extra run,
    on a new run of each side, all marked forced. ``reform`` is None for a
    report of the baseline alone. ``variables`` lists the variables each
    simulation run the re-run inserts calculates, or is None for every
    variable.
    """

    report_id: UUID
    run_id: UUID
    tax_benefit_model_version_id: UUID
    year: int
    versions: RunVersions
    baseline: HouseholdRerunSide
    reform: HouseholdRerunSide | None
    forced: bool = False
    variables: tuple[str, ...] | None = None

    @property
    def named_sides(self) -> dict[Side, HouseholdRerunSide]:
        """Return each side the re-run calculates, by its name."""
        sides: dict[Side, HouseholdRerunSide] = {"baseline": self.baseline}
        if self.reform is not None:
            sides["reform"] = self.reform
        return sides

    @property
    def sides(self) -> tuple[HouseholdRerunSide, ...]:
        """Return each side the re-run calculates, the baseline's first."""
        return (self.baseline,) if self.reform is None else (self.baseline, self.reform)

    @property
    def simulation_run_ids(self) -> tuple[UUID, ...]:
        """Return the IDs the re-run's sides propose for their simulation runs.

        A forced re-run creates them all; an unforced one only those it
        inserts.
        """
        return tuple(side.simulation_run_id for side in self.sides)


@dataclass(frozen=True)
class NewSimulationRerun:
    """A stored simulation's new run, on the request's versions and catalog rows."""

    simulation_id: UUID
    run_id: UUID
    population: EconomyPopulation
    versions: RunVersions


class RerunRecordDeletedError(LookupError):
    """The re-run's report or simulation was deleted after the re-run read it.

    The database refused the new run's key to the record itself; nothing was
    created.
    """


def lock_reruns_of(session: Session, record_id: UUID) -> None:
    """Wait for, then hold until the transaction ends, the record's re-run lock.

    It is a transaction-level advisory lock keyed on the record's ID, which
    any role may take: a second re-run of the same report waits here until
    the first one's transaction ends, then sees its run, which an economy
    or household report's re-run, or a budget window's, joins. A
    simulation's re-run takes none, as API v1's index on runs
    lets one joinable run exist, and neither does a forced re-run, which
    nothing joins.
    """
    session.execute(
        select(
            func.pg_advisory_xact_lock(
                func.hashtextextended(literal(f"rerun:{record_id}"), 0)
            )
        )
    )


def insert_report_rerun(session: Session, rerun: NewReportRerun) -> FoundReportRun:
    """Join the report's run on the re-run's versions, or create it, pending.

    A single-year report's re-run (the service re-runs a budget window with
    ``insert_window_rerun``). Unless the re-run is forced, take the
    report's re-run lock and join the report's run on the re-run's versions
    that hasn't failed and wasn't forced, when there is one. Otherwise each
    side joins its simulation's run on those versions, or inserts one
    (``find_or_insert_side_runs``), and the report run naming them is
    inserted, unless another request inserted one after the lookup: that
    run is joined, and this call's simulation runs are taken back. A forced
    re-run inserts its runs, marked forced, and is never joined. Return the
    run and whether this call created it, which only then needs its Modal
    call.

    Raise RerunRecordDeletedError when the database refuses the new run's
    key to the report, which no longer exists, and
    EconomyRecordReferenceError when it refuses another row the new runs
    name, such as a side's simulation; either refusal ends the caller's
    transaction, or its savepoint.
    """
    versions = rerun.versions
    if not rerun.forced:
        lock_reruns_of(session, rerun.report_id)
        joined = find_joinable_report_run(
            session,
            report_id=rerun.report_id,
            country_package_version=versions.country_package_version,
            policyengine_version=versions.policyengine_version,
        )
        if joined is not None:
            return joined
    row = _rerun_report_run_row(
        run_id=rerun.run_id, report_id=rerun.report_id, versions=versions
    )
    sides: dict[Side, RerunSide] = {"baseline": rerun.baseline, "reform": rerun.reform}
    with _record_checked(ReportRun.report_id), references_checked():
        if rerun.forced:
            for side in sides.values():
                insert_simulation_run(
                    session,
                    run_id=side.simulation_run_id,
                    simulation_id=side.simulation_id,
                    population=rerun.population,
                    versions=versions,
                    forced=True,
                )
            return _insert_forced_report_run(session, row, sides)
        found, _ = find_or_insert_report_run_on_sides(
            session,
            row,
            {
                name: simulation_run_row(
                    run_id=side.simulation_run_id,
                    simulation_id=side.simulation_id,
                    population=rerun.population,
                    versions=versions,
                )
                for name, side in sides.items()
            },
        )
        return found


def insert_report_rerun_with_cliffs(
    session: Session, rerun: NewReportRerun, proposed: ProposedCliffs
) -> FoundReportRerun:
    """Join or create the report's run, with its runs' cliff calculations.

    As ``insert_report_rerun``, then, in the same transaction, finds or
    inserts the cliff calculation of each simulation run that report run
    names, joined or created (``find_or_insert_report_run_cliffs``).
    """
    run = insert_report_rerun(session, rerun)
    return FoundReportRerun(
        run=run, cliffs=find_or_insert_report_run_cliffs(session, run, proposed)
    )


def _rerun_report_run_row(
    *, run_id: UUID, report_id: UUID, versions: RunVersions
) -> dict[str, Any]:
    """Return a re-run's report run as inserted, without its sides' runs."""
    return {
        "id": run_id,
        "report_id": report_id,
        "budget_window_run_id": None,
        "year": None,
        "country_package_version": versions.country_package_version,
        "policyengine_version": versions.policyengine_version,
        "status": ReportRunStatus.PENDING,
        "modal_call_id": None,
    }


def _insert_forced_report_run(
    session: Session,
    row: dict[str, Any],
    side_runs: Mapping[Side, RerunSide | HouseholdRerunSide],
) -> FoundReportRun:
    """Insert a forced re-run's report run, naming its sides' new runs."""
    reform = side_runs.get("reform")
    baseline_run_id = side_runs["baseline"].simulation_run_id
    reform_run_id = None if reform is None else reform.simulation_run_id
    session.execute(
        insert(ReportRun).values(
            {
                **row,
                "baseline_simulation_run_id": baseline_run_id,
                "reform_simulation_run_id": reform_run_id,
                "forced": True,
            }
        )
    )
    return FoundReportRun(
        id=row["id"],
        inserted=True,
        status=ReportRunStatus.PENDING,
        baseline_simulation_run_id=baseline_run_id,
        reform_simulation_run_id=reform_run_id,
    )


def insert_window_rerun(session: Session, rerun: NewWindowRerun) -> FoundBudgetWindow:
    """Join the window's run on the re-run's versions, or create it, pending.

    Unforced (a keyed window's re-run), take the report's re-run lock and
    join the report's window run on the re-run's catalog and .py versions
    that hasn't failed and isn't a recalculation, with its year runs;
    otherwise insert the window run (``find_or_insert_window_run``, so a
    concurrent one is joined) and each year's report run on its sides'
    simulation runs, found or inserted (``insert_window_years``), as the
    window's create does (C1 · 24's answer 8). A forced re-run
    (``recalculate``) takes no lock, is never refused, and inserts an extra
    window run on new runs of every year, all marked forced. Every new run
    is pending with no Modal call; the window run records its .py version.
    Return the window run and its years, which
    only when this call inserted the window run need their first years
    started. Raise as ``insert_report_rerun`` does.
    """
    versions = rerun.versions
    years = tuple(
        WindowYearToInsert(
            year=window_year.year,
            report_run_id=window_year.report_run_id,
            simulation_ids={
                "baseline": window_year.baseline.simulation_id,
                "reform": window_year.reform.simulation_id,
            },
            proposed_run_ids={
                "baseline": window_year.baseline.simulation_run_id,
                "reform": window_year.reform.simulation_run_id,
            },
        )
        for window_year in rerun.years
    )
    row = window_run_row(
        run_id=rerun.window_run_id,
        report_id=rerun.report_id,
        population=rerun.population,
        versions=versions,
        recalculate=rerun.recalculate,
    )
    with (
        _record_checked(BudgetWindowRun.report_id, ReportRun.report_id),
        references_checked(),
    ):
        if rerun.recalculate:
            # First, so a report deleted after its reads is told apart from
            # a year's simulation deleted with it.
            session.execute(insert(BudgetWindowRun).values(row))
            window_run = FoundWindowRun(
                id=rerun.window_run_id, inserted=True, status=ReportRunStatus.PENDING
            )
        else:
            lock_reruns_of(session, rerun.report_id)
            joined = find_joinable_window_run(
                session,
                report_id=rerun.report_id,
                tax_benefit_model_version_id=(
                    rerun.population.tax_benefit_model_version_id
                ),
                policyengine_version=versions.policyengine_version,
            )
            window_run = (
                joined
                if joined is not None
                else find_or_insert_window_run(session, row)
            )
            if not window_run.inserted:
                return FoundBudgetWindow(
                    report_id=rerun.report_id,
                    report_inserted=False,
                    window_run=window_run,
                    years=stored_window_years(
                        session,
                        window_run.id,
                        {
                            (year.year, side): year.simulation_ids[side]
                            for year in years
                            for side in ("baseline", "reform")
                        },
                    ),
                )
        found_years = insert_window_years(
            session,
            years,
            report_id=rerun.report_id,
            window_run_id=rerun.window_run_id,
            population=rerun.population,
            versions=versions,
            forced=rerun.recalculate,
        )
    return FoundBudgetWindow(
        report_id=rerun.report_id,
        report_inserted=False,
        window_run=window_run,
        years=found_years,
    )


def insert_household_report_rerun(
    session: Session, rerun: NewHouseholdReportRerun
) -> FoundReportRun:
    """Join the household report's run on the re-run's versions, or create it.

    The report run names no budget-window run;
    each side's run is of the report's own household simulation, with no
    Modal call: the service then starts one household function call for a
    report run it created. Unforced (a keyed report's re-run), take the
    report's re-run lock and join the report's run on the re-run's versions
    that hasn't failed and wasn't forced, when there is one; otherwise each
    side joins its simulation's run on those versions, or inserts one, under
    a new report run (``find_or_insert_report_run_on_sides``), as an
    economy report's re-run does (C1 · 24's answer 8). A forced re-run, as
    every re-run of a household report without keys is (interim answer B),
    takes no lock and is never refused: its report run and a new run of
    each side are marked forced, which nothing joins and the
    one-unfailed-run indexes leave out. Each simulation run it inserted
    records the re-run's ``variables``, when it lists them. Return the run
    and whether this call created it, which only then needs its call. Raise
    as ``insert_report_rerun`` does.
    """
    versions = rerun.versions
    row = _rerun_report_run_row(
        run_id=rerun.run_id, report_id=rerun.report_id, versions=versions
    )
    sides = rerun.named_sides
    if not rerun.forced:
        lock_reruns_of(session, rerun.report_id)
        joined = find_joinable_report_run(
            session,
            report_id=rerun.report_id,
            country_package_version=versions.country_package_version,
            policyengine_version=versions.policyengine_version,
        )
        if joined is not None:
            return joined
    with _record_checked(ReportRun.report_id), references_checked():
        if rerun.forced:
            for side in sides.values():
                insert_household_simulation_run(
                    session,
                    run_id=side.simulation_run_id,
                    simulation_id=side.simulation_id,
                    year=rerun.year,
                    tax_benefit_model_version_id=rerun.tax_benefit_model_version_id,
                    versions=versions,
                    forced=True,
                )
            forced_run = _insert_forced_report_run(session, row, sides)
            _record_variables(session, rerun, sides.values())
            return forced_run
        found, side_runs = find_or_insert_report_run_on_sides(
            session,
            row,
            {
                name: household_simulation_run_row(
                    run_id=side.simulation_run_id,
                    simulation_id=side.simulation_id,
                    year=rerun.year,
                    tax_benefit_model_version_id=rerun.tax_benefit_model_version_id,
                    versions=versions,
                )
                for name, side in sides.items()
            },
        )
        _record_variables(
            session,
            rerun,
            [
                HouseholdRerunSide(
                    simulation_id=sides[name].simulation_id, simulation_run_id=run.id
                )
                for name, run in side_runs.items()
                if run.inserted
            ],
        )
        return found


def _record_variables(
    session: Session,
    rerun: NewHouseholdReportRerun,
    inserted: Iterable[HouseholdRerunSide],
) -> None:
    """Record the re-run's list on each simulation run it inserted, if it lists one."""
    if rerun.variables is None:
        return
    record_household_run_variables(
        session,
        {side.simulation_run_id: side.simulation_id for side in inserted},
        rerun.variables,
    )


def insert_simulation_rerun(
    session: Session, rerun: NewSimulationRerun
) -> FoundSimulationRun:
    """Join the simulation's run on the re-run's versions, or create it, pending.

    The run joined is the simulation's that hasn't failed and wasn't forced,
    on the same year, catalog version, country package and .py versions;
    otherwise ``rerun.run_id`` is created with no call. Return the run and
    whether this call created it, which only then needs its Modal call.
    Raise RerunRecordDeletedError or EconomyRecordReferenceError as
    ``insert_report_rerun`` does.
    """
    with _record_checked(SimulationRun.simulation_id), references_checked():
        return find_or_insert_simulation_run(
            session,
            simulation_run_row(
                run_id=rerun.run_id,
                simulation_id=rerun.simulation_id,
                population=rerun.population,
                versions=rerun.versions,
            ),
        )


@contextmanager
def _record_checked(*own_keys: InstrumentedAttribute[Any]) -> Iterator[None]:
    """Turn a refusal of a new run's key to the record into RerunRecordDeletedError.

    ``own_keys`` are those keys' mapped attributes; a refusal of any other
    row propagates unchanged.
    """
    try:
        yield
    except EconomyRecordReferenceError as error:
        refused = (error.table_name, error.column_name)
        if refused in {(key.class_.__tablename__, key.key) for key in own_keys}:
            raise RerunRecordDeletedError from None
        raise


# The definition reads moved to rerun_definitions; their names stay importable here.
__all__ = [
    "FoundReportRerun",
    "HouseholdRerunSide",
    "NewHouseholdReportRerun",
    "NewReportRerun",
    "NewSimulationRerun",
    "NewWindowRerun",
    "RecordKind",
    "ReportDefinition",
    "RerunRecordDeletedError",
    "RerunSide",
    "SideDefinition",
    "SimulationDefinition",
    "WindowRerunYear",
    "WindowYearDefinition",
    "insert_household_report_rerun",
    "insert_report_rerun",
    "insert_report_rerun_with_cliffs",
    "insert_simulation_rerun",
    "insert_window_rerun",
    "lock_reruns_of",
    "read_report_definition",
    "read_simulation_definition",
]
