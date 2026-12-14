"""Find a budget window by key, with its window run, or create them (answer 8).

A budget window compares the same baseline and reform in each year of a
window of 1 to 75 consecutive years. Identical window requests, together or
apart, end on the same report, simulations, window run and year runs, as
economy reports do (``keyed_economy_records``), and only the request that
inserted the window run starts its first years. A window's create runs, in
one transaction:

1. each year's simulations by their keys (``definition_keys``, each of its
   own year), in key order across every year; two sides with one key name
   one simulation;
2. the report by its key, which holds the window's first year and size,
   naming the first year's simulations;
3. the report's window run on the request's catalog version and .py version
   that hasn't failed and isn't a recalculation: when there is one, the
   request joins it, with its year runs, and inserts nothing more;
4. otherwise the window run, recording its .py version, against API v1's
   window run index (``find_or_insert_window_run``), so a request inserting
   one another request has inserted waits for it and joins it;
   then each distinct simulation's run on those versions, catalog version
   and year that hasn't failed and wasn't forced, found or inserted in
   simulation ID order, and each year's report run naming them.

A year's simulation run may be a single-year report's, or another window's,
pending, running or succeeded (answers 4 and 5). Rows keep random IDs: the
IDs a request proposes are used only for the rows it inserts.

Steps 1 and 2 are also a create of their own, with no window run
(``find_or_create_budget_window_without_run``, D4 · 0): a re-run gives
such a window its first window run, finding each year's simulations by
key (``rerun_definitions``).
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from sqlalchemy import insert, select

from policyengine_simulation_persistence.budget_window_records import (
    check_window_years,
)
from policyengine_simulation_persistence.economy_run_records import (
    insert_simulation_run,
    references_checked,
    simulation_run_row,
)
from policyengine_simulation_persistence.keyed_economy_records import (
    REPORT_SIDES,
    FoundSide,
    ProposedSide,
    Side,
    economy_report_row,
    economy_simulation_row,
)
from policyengine_simulation_persistence.shared_rows import (
    FoundWindowRun,
    find_joinable_window_run,
    find_or_insert_report,
    find_or_insert_simulation,
    find_or_insert_simulation_runs,
    find_or_insert_window_run,
)
from policyengine_simulation_persistence.tables import (
    ReportRun,
    ReportRunStatus,
)

if TYPE_CHECKING:
    from collections.abc import Sequence
    from uuid import UUID

    from sqlalchemy.orm import Session

    from policyengine_simulation_persistence.definition_keys import (
        EconomyReportDefinition,
    )
    from policyengine_simulation_persistence.economy_run_records import (
        EconomyPopulation,
        RunVersions,
    )
    from policyengine_simulation_persistence.shared_rows import FoundRow

# A window year's side: its year and the side's name.
type YearSide = tuple[int, Side]


@dataclass(frozen=True)
class WindowYearToInsert:
    """A window year to insert: its report run and each side's simulation.

    ``proposed_run_ids`` are the IDs each side's run gets if it is inserted.
    """

    year: int
    report_run_id: UUID
    simulation_ids: dict[Side, UUID]
    proposed_run_ids: dict[Side, UUID]


@dataclass(frozen=True)
class KeyedWindowYear:
    """A year a window request names: the IDs its rows get if it inserts them."""

    year: int
    report_run_id: UUID
    baseline: ProposedSide
    reform: ProposedSide


@dataclass(frozen=True)
class WindowYearDefinition:
    """One year of a budget window, and its sides' simulations.

    In a re-run's read they are the simulations of the runs that year's
    report run of the newest calculation names (a year that joined another
    report's run names that run's simulation), or, for a keyed window with
    no calculation, those found by key. A create without a run proposes
    them, and answers those it found or inserted.
    """

    year: int
    baseline_simulation_id: UUID
    reform_simulation_id: UUID


def _check_window(
    definition: EconomyReportDefinition, population: EconomyPopulation, years: list[int]
) -> None:
    """Refuse years that aren't the definition's, 1 to 75 from its first."""
    check_window_years(population.year, years)
    if (definition.year, definition.budget_window_size) != (
        population.year,
        len(years),
    ):
        msg = "a window's definition names its first year and its length"
        raise ValueError(msg)


@dataclass(frozen=True)
class KeyedBudgetWindowWithoutRun:
    """A budget window and each year's simulations, found by key or created.

    It is a create with no window run (D4 · 0). ``years`` proposes each
    year's simulations' IDs, from the first year, one at a time; the other
    fields are as ``KeyedBudgetWindow`` describes them.
    """

    definition: EconomyReportDefinition
    report_id: UUID
    tax_benefit_model_id: UUID
    population: EconomyPopulation
    inputs: dict[str, Any]
    years: tuple[WindowYearDefinition, ...]

    def __post_init__(self) -> None:
        """Refuse years that aren't the definition's, 1 to 75 from its first."""
        _check_window(
            self.definition, self.population, [year.year for year in self.years]
        )

    def population_in(self, year: int) -> EconomyPopulation:
        """Return what the window's simulations of ``year`` calculate on."""
        return replace(self.population, year=year)


@dataclass(frozen=True)
class FoundBudgetWindowWithoutRun:
    """The window report and each year's simulations a create without a run ended on."""

    report_id: UUID
    report_inserted: bool
    years: tuple[WindowYearDefinition, ...]


@dataclass(frozen=True)
class KeyedBudgetWindow:
    """A budget window a request names, found by key or created with its run.

    ``definition`` is the window's report: its first year, its size and the
    sides and options every year shares. ``population`` is the first
    year's, on the request's catalog version; each year calculates on the
    same catalog version, region and dataset in its own year. ``inputs`` is
    what ``reports.inputs`` stores (the SPM selection, answer 4). ``years``
    runs from the first year, one at a time.
    """

    definition: EconomyReportDefinition
    report_id: UUID
    window_run_id: UUID
    tax_benefit_model_id: UUID
    population: EconomyPopulation
    versions: RunVersions
    inputs: dict[str, Any]
    years: tuple[KeyedWindowYear, ...]

    def __post_init__(self) -> None:
        """Refuse years that aren't the definition's, 1 to 75 from its first."""
        _check_window(
            self.definition, self.population, [year.year for year in self.years]
        )

    @property
    def without_run(self) -> KeyedBudgetWindowWithoutRun:
        """Return the window and each year's simulations it names, with no run."""
        return KeyedBudgetWindowWithoutRun(
            definition=self.definition,
            report_id=self.report_id,
            tax_benefit_model_id=self.tax_benefit_model_id,
            population=self.population,
            inputs=self.inputs,
            years=tuple(
                WindowYearDefinition(
                    year=window_year.year,
                    baseline_simulation_id=window_year.baseline.simulation_id,
                    reform_simulation_id=window_year.reform.simulation_id,
                )
                for window_year in self.years
            ),
        )


@dataclass(frozen=True)
class FoundWindowYear:
    """A year of the window run a request ended on: its report run and sides.

    Each side's ``run_inserted`` says whether this request inserted the
    run; a joined window's years inserted none.
    """

    year: int
    report_run_id: UUID
    baseline: FoundSide
    reform: FoundSide


@dataclass(frozen=True)
class FoundBudgetWindow:
    """The window report and window run a request ended on, and its years."""

    report_id: UUID
    report_inserted: bool
    window_run: FoundWindowRun
    years: tuple[FoundWindowYear, ...]


def find_or_create_budget_window(
    session: Session, request: KeyedBudgetWindow
) -> FoundBudgetWindow:
    """Find the window the request names, and its window run, or create them.

    Raise EconomyRecordReferenceError when the database refuses a row an
    insert names, and SharedRowNotSettledError when a run keeps failing
    between a lookup's insert and its read; either ends the caller's
    transaction, or its savepoint.
    """
    with references_checked():
        report, simulation_ids = _find_or_insert_window_rows(
            session, request.without_run
        )
        return _find_or_create_window_run(session, request, report, simulation_ids)


def _find_or_create_window_run(
    session: Session,
    request: KeyedBudgetWindow,
    report: FoundRow,
    simulation_ids: dict[YearSide, UUID],
) -> FoundBudgetWindow:
    """Join the window's run on the request's versions, or create it with its years.

    Steps 3 and 4 of a create (the module's), after its report and each
    year's simulations were found or inserted.
    """
    versions = request.versions
    joined = find_joinable_window_run(
        session,
        report_id=report.id,
        tax_benefit_model_version_id=request.population.tax_benefit_model_version_id,
        policyengine_version=versions.policyengine_version,
    )
    if joined is None:
        # The window run first: a request inserting one another request
        # has inserted waits for it, then joins it with its year runs.
        window_run = find_or_insert_window_run(
            session,
            window_run_row(
                run_id=request.window_run_id,
                report_id=report.id,
                population=request.population,
                versions=versions,
                recalculate=False,
            ),
        )
        if window_run.inserted:
            years = insert_window_years(
                session,
                _years_to_insert(request, simulation_ids),
                report_id=report.id,
                window_run_id=request.window_run_id,
                population=request.population,
                versions=versions,
                forced=False,
            )
            return FoundBudgetWindow(
                report_id=report.id,
                report_inserted=report.inserted,
                window_run=window_run,
                years=years,
            )
        joined = window_run
    return FoundBudgetWindow(
        report_id=report.id,
        report_inserted=report.inserted,
        window_run=joined,
        years=stored_window_years(session, joined.id, simulation_ids),
    )


def find_or_create_budget_window_without_run(
    session: Session, request: KeyedBudgetWindowWithoutRun
) -> FoundBudgetWindowWithoutRun:
    """Find the window the request names, and each year's simulations, or create them.

    Steps 1 and 2 of a create (the module's), with no window run: a window
    found keeps whatever runs it has, and a window created has none. Raise
    as ``find_or_create_budget_window`` does.
    """
    with references_checked():
        report, simulation_ids = _find_or_insert_window_rows(session, request)
    return FoundBudgetWindowWithoutRun(
        report_id=report.id,
        report_inserted=report.inserted,
        years=tuple(
            WindowYearDefinition(
                year=window_year.year,
                baseline_simulation_id=simulation_ids[window_year.year, "baseline"],
                reform_simulation_id=simulation_ids[window_year.year, "reform"],
            )
            for window_year in request.years
        ),
    )


def _find_or_insert_window_rows(
    session: Session, request: KeyedBudgetWindowWithoutRun
) -> tuple[FoundRow, dict[YearSide, UUID]]:
    """Return the window's report and each year's simulations, found or inserted.

    The report names its first year's simulations.
    """
    simulation_ids = _find_or_insert_simulations(session, request)
    first_year = request.years[0].year
    report = find_or_insert_report(
        session,
        economy_report_row(
            request.definition,
            report_id=request.report_id,
            tax_benefit_model_id=request.tax_benefit_model_id,
            population=request.population,
            inputs=request.inputs,
            simulation_ids={
                side: simulation_ids[first_year, side] for side in REPORT_SIDES
            },
        ),
    )
    return report, simulation_ids


def window_run_row(
    *,
    run_id: UUID,
    report_id: UUID,
    population: EconomyPopulation,
    versions: RunVersions,
    recalculate: bool,
) -> dict[str, Any]:
    """Return a window's new run as inserted, pending, with its .py version.

    ``recalculate`` marks a forced re-run's, which nothing joins.
    """
    return {
        "id": run_id,
        "report_id": report_id,
        "tax_benefit_model_version_id": population.tax_benefit_model_version_id,
        "policyengine_version": versions.policyengine_version,
        "recalculate": recalculate,
        "status": ReportRunStatus.PENDING,
    }


def window_year_run_row(  # noqa: PLR0913  # the year's run, then what it calculates on
    *,
    run_id: UUID,
    report_id: UUID,
    window_run_id: UUID,
    year: int,
    side_runs: dict[Side, UUID],
    versions: RunVersions,
    forced: bool,
) -> dict[str, Any]:
    """Return a window year's report run as inserted, pending with no call."""
    return {
        "id": run_id,
        "report_id": report_id,
        "baseline_simulation_run_id": side_runs["baseline"],
        "reform_simulation_run_id": side_runs["reform"],
        "budget_window_run_id": window_run_id,
        "year": year,
        "country_package_version": versions.country_package_version,
        "policyengine_version": versions.policyengine_version,
        "status": ReportRunStatus.PENDING,
        "modal_call_id": None,
        "forced": forced,
    }


def _find_or_insert_simulations(
    session: Session, request: KeyedBudgetWindowWithoutRun
) -> dict[YearSide, UUID]:
    """Return each year's sides' simulation IDs, found by key or inserted.

    In key order across every year, so two transactions never wait for each
    other in opposite orders; two sides with one key name one simulation.
    """
    proposed: dict[YearSide, UUID] = {}
    by_key: dict[str, list[YearSide]] = {}
    for window_year in request.years:
        proposed_ids: dict[Side, UUID] = {
            "baseline": window_year.baseline_simulation_id,
            "reform": window_year.reform_simulation_id,
        }
        for side in REPORT_SIDES:
            year_side: YearSide = (window_year.year, side)
            proposed[year_side] = proposed_ids[side]
            key = request.definition.simulation(side, year=window_year.year)
            by_key.setdefault(key.definition_key, []).append(year_side)
    simulation_ids: dict[YearSide, UUID] = {}
    for key in sorted(by_key):
        year_sides = by_key[key]
        year, side = year_sides[0]
        found = find_or_insert_simulation(
            session,
            economy_simulation_row(
                request.definition.simulation(side, year=year),
                proposed[year, side],
                request.population_in(year),
            ),
        )
        for year_side in year_sides:
            simulation_ids[year_side] = found.id
    return simulation_ids


def insert_window_years(  # noqa: PLR0913  # the years, then the window they belong to
    session: Session,
    years: Sequence[WindowYearToInsert],
    *,
    report_id: UUID,
    window_run_id: UUID,
    population: EconomyPopulation,
    versions: RunVersions,
    forced: bool,
) -> tuple[FoundWindowYear, ...]:
    """Name each year's side runs, then insert each year's report run, pending.

    Unforced, each distinct simulation's run on ``versions`` and its year's
    catalog rows (``population`` is the first year's) that hasn't failed
    and wasn't forced is found, or inserted with its side's proposed ID, in
    simulation ID order; one simulation on both sides of a year gets one
    run. Forced, each side gets a new run, marked forced like the year's
    report run. A keyed window's create and every window re-run share this.
    """
    if forced:
        for window_year in years:
            for side in REPORT_SIDES:
                insert_simulation_run(
                    session,
                    run_id=window_year.proposed_run_ids[side],
                    simulation_id=window_year.simulation_ids[side],
                    population=replace(population, year=window_year.year),
                    versions=versions,
                    forced=True,
                )
        found_years = tuple(
            _found_year(
                window_year,
                {
                    side: (window_year.proposed_run_ids[side], True)
                    for side in REPORT_SIDES
                },
            )
            for window_year in years
        )
    else:
        rows: dict[UUID, dict[str, Any]] = {}
        for window_year in years:
            # The reform first, so one simulation on both sides keeps the
            # baseline's proposed ID.
            for side in reversed(REPORT_SIDES):
                simulation_id = window_year.simulation_ids[side]
                rows[simulation_id] = simulation_run_row(
                    run_id=window_year.proposed_run_ids[side],
                    simulation_id=simulation_id,
                    population=replace(population, year=window_year.year),
                    versions=versions,
                )
        runs = find_or_insert_simulation_runs(session, rows)
        found_years = tuple(
            _found_year(
                window_year,
                {
                    side: (
                        runs[window_year.simulation_ids[side]].id,
                        runs[window_year.simulation_ids[side]].inserted,
                    )
                    for side in REPORT_SIDES
                },
            )
            for window_year in years
        )
    # A multi-row insert leaves out a None unless told to send it.
    session.execute(
        insert(ReportRun).execution_options(render_nulls=True),
        [
            window_year_run_row(
                run_id=year.report_run_id,
                report_id=report_id,
                window_run_id=window_run_id,
                year=year.year,
                side_runs={
                    "baseline": year.baseline.simulation_run_id,
                    "reform": year.reform.simulation_run_id,
                },
                versions=versions,
                forced=forced,
            )
            for year in found_years
        ],
    )
    return found_years


def _found_year(
    window_year: WindowYearToInsert, side_runs: dict[Side, tuple[UUID, bool]]
) -> FoundWindowYear:
    """Return a year as inserted, naming each side's run and who inserted it."""
    sides = {
        side: FoundSide(
            simulation_id=window_year.simulation_ids[side],
            simulation_run_id=side_runs[side][0],
            run_inserted=side_runs[side][1],
        )
        for side in REPORT_SIDES
    }
    return FoundWindowYear(
        year=window_year.year,
        report_run_id=window_year.report_run_id,
        baseline=sides["baseline"],
        reform=sides["reform"],
    )


def _sides(
    window_year: KeyedWindowYear, *, reform_first: bool
) -> tuple[tuple[Side, ProposedSide], ...]:
    """Return the year's sides by name, the baseline's first unless asked."""
    sides: tuple[tuple[Side, ProposedSide], ...] = (
        ("baseline", window_year.baseline),
        ("reform", window_year.reform),
    )
    return sides[::-1] if reform_first else sides


def _years_to_insert(
    request: KeyedBudgetWindow, simulation_ids: dict[YearSide, UUID]
) -> tuple[WindowYearToInsert, ...]:
    """Return the request's years on the simulations their keys found."""
    return tuple(
        WindowYearToInsert(
            year=window_year.year,
            report_run_id=window_year.report_run_id,
            simulation_ids={
                side: simulation_ids[window_year.year, side] for side in REPORT_SIDES
            },
            proposed_run_ids={
                side: side_ids.simulation_run_id
                for side, side_ids in _sides(window_year, reform_first=False)
            },
        )
        for window_year in request.years
    )


def stored_window_years(
    session: Session,
    window_run_id: UUID,
    simulation_ids: dict[YearSide, UUID],
) -> tuple[FoundWindowYear, ...]:
    """Return a window run's years, as its year runs name them, none inserted now.

    Raise ValueError when its years aren't the request's: a window run of
    one report always has them.
    """
    rows = session.execute(
        select(
            ReportRun.id,
            ReportRun.year,
            ReportRun.baseline_simulation_run_id,
            ReportRun.reform_simulation_run_id,
        )
        .where(ReportRun.budget_window_run_id == window_run_id)
        .order_by(ReportRun.year)
    ).all()
    requested = sorted({year for year, _ in simulation_ids})
    if [row.year for row in rows] != requested:
        msg = f"window run {window_run_id} has other years than its report's"
        raise ValueError(msg)
    return tuple(
        FoundWindowYear(
            year=row.year,
            report_run_id=row.id,
            baseline=FoundSide(
                simulation_id=simulation_ids[row.year, "baseline"],
                simulation_run_id=row.baseline_simulation_run_id,
                run_inserted=False,
            ),
            reform=FoundSide(
                simulation_id=simulation_ids[row.year, "reform"],
                simulation_run_id=row.reform_simulation_run_id,
                run_inserted=False,
            ),
        )
        for row in rows
    )
