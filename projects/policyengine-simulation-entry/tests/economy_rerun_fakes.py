"""A fake of the economy store with re-runs, and stored records to re-run.

The store's own reads and writes are tested against PostgreSQL in the
persistence library; here a fake records what the re-run service asks of it.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, NoReturn
from uuid import UUID

from economy_service_fakes import (
    CREATED_AT,
    DYNAMIC_ID,
    POLICY_ID,
    REFORM,
    FakeCaller,
    FakeWorkers,
    numbered_ids,
)
from policyengine_simulation_entry.economy_reruns import EconomyRerunService
from policyengine_simulation_entry.economy_submissions import ServiceSettings
from policyengine_simulation_persistence import (
    BudgetWindowInputs,
    EconomyReportInputs,
    EconomySimulationInputs,
    FoundBudgetWindow,
    FoundReportRerun,
    FoundReportRun,
    FoundSide,
    FoundSimulationRun,
    FoundWindowRun,
    FoundWindowYear,
    ReportDefinition,
    ReportRunStatus,
    SideDefinition,
    SimulationChoice,
    SimulationDefinition,
    SimulationInputs,
    SimulationStatus,
    WindowYearDefinition,
)
from test_budget_window_submissions import FakeAdvancer, FakeWindowStore

if TYPE_CHECKING:
    from policyengine_simulation_entry.household_report_reruns import (
        HouseholdReportReruns,
    )
    from policyengine_simulation_persistence import (
        EconomyRequest,
        NewReportRerun,
        NewSimulationRerun,
        NewWindowRerun,
        ProposedCliffs,
    )

REPORT_ID = UUID("00000000-0000-4000-8000-0000000000a1")
BASELINE_SIMULATION_ID = UUID("00000000-0000-4000-8000-0000000000a2")
REFORM_SIMULATION_ID = UUID("00000000-0000-4000-8000-0000000000a3")
SIMULATION_ID = UUID("00000000-0000-4000-8000-0000000000a4")
CURRENT_LAW = SimulationChoice(policy_id=None, dynamic_id=None)
REFORM_CHOICE = SimulationChoice(policy_id=POLICY_ID, dynamic_id=DYNAMIC_ID)
# A report stored before C1 · 27 kept the request's options; one asking for
# cliffs asks for its runs' cliffs when re-run, and its stored option never
# reaches the coordinator.
STORED_OPTIONS: dict[str, Any] = {
    "include_cliffs": False,
    "spm": {"geography_kind": "national"},
}
STORED_REPORT = ReportDefinition(
    id=REPORT_ID,
    country="us",
    kind="economy",
    year=2026,
    region_code="us",
    dataset_name="populace_us_2024",
    inputs=STORED_OPTIONS,
    baseline=SideDefinition(simulation_id=BASELINE_SIMULATION_ID, choice=CURRENT_LAW),
    reform=SideDefinition(simulation_id=REFORM_SIMULATION_ID, choice=REFORM_CHOICE),
)
# A stored budget window of three years, each with its own simulations.
WINDOW_SIMULATION_IDS = {
    year: (
        UUID(f"00000000-0000-4000-8000-00000000{year}"),
        UUID(f"00000000-0000-4000-8000-00000001{year}"),
    )
    for year in (2026, 2027, 2028)
}
STORED_WINDOW = ReportDefinition(
    id=REPORT_ID,
    country="us",
    kind="budget_window",
    year=2026,
    region_code="us",
    dataset_name="populace_us_2024",
    inputs=STORED_OPTIONS,
    baseline=SideDefinition(
        simulation_id=WINDOW_SIMULATION_IDS[2026][0], choice=CURRENT_LAW
    ),
    reform=SideDefinition(
        simulation_id=WINDOW_SIMULATION_IDS[2026][1], choice=REFORM_CHOICE
    ),
    budget_window_size=3,
    window_years=tuple(
        WindowYearDefinition(
            year=year,
            baseline_simulation_id=baseline_id,
            reform_simulation_id=reform_id,
        )
        for year, (baseline_id, reform_id) in WINDOW_SIMULATION_IDS.items()
    ),
)
STORED_SIMULATION = SimulationDefinition(
    id=SIMULATION_ID,
    country="us",
    kind="economy",
    year=2027,
    region_code="us",
    dataset_name="populace_us_2024",
    choice=SimulationChoice(policy_id=POLICY_ID, dynamic_id=None),
)


@dataclass
class FakeRerunStore(FakeWindowStore):
    """Records the re-run reads and writes, and answers as told.

    A budget window's re-run is recorded in ``windows``, as a new window is,
    where the fake advancer finds it.

    ``inputs_failure`` is raised by a re-run's read of its inputs, and
    ``rerun_failure`` by its create instead of recording it. A simulation
    re-run joins ``joined_simulation_run`` when one is given, and otherwise
    creates its own run; a report re-run joins ``joined_report_run`` the
    same way.
    """

    report_definition: ReportDefinition | None = STORED_REPORT
    simulation_definition: SimulationDefinition | None = STORED_SIMULATION
    inputs_failure: Exception | None = None
    rerun_failure: Exception | None = None
    rerun_reads: list[tuple[EconomyRequest, Any]] = field(default_factory=list)
    report_reruns: list[NewReportRerun] = field(default_factory=list)
    simulation_reruns: list[NewSimulationRerun] = field(default_factory=list)
    joined_simulation_run: FoundSimulationRun | None = None
    joined_report_run: FoundReportRun | None = None
    # A keyed window's run on the re-run's versions, which an unforced
    # re-run joins.
    joined_window: FoundBudgetWindow | None = None
    # The side runs a keyed report's re-run joins, by side, in place of the
    # runs it proposes.
    joined_side_runs: dict[str, UUID] = field(default_factory=dict)
    # A keyed report with one simulation on both sides: the store inserts one
    # run, with the baseline's proposed ID, and names it on both sides.
    one_run_on_both_sides: bool = False

    def read_report_definition(self, report_id: UUID) -> ReportDefinition | None:
        if self.read_failure is not None:
            raise self.read_failure
        stored = self.report_definition
        return stored if stored is not None and stored.id == report_id else None

    def read_simulation_definition(
        self, simulation_id: UUID
    ) -> SimulationDefinition | None:
        if self.read_failure is not None:
            raise self.read_failure
        stored = self.simulation_definition
        return stored if stored is not None and stored.id == simulation_id else None

    def read_report_rerun_inputs(
        self,
        request: EconomyRequest,
        *,
        baseline: SideDefinition,
        reform: SideDefinition,
    ) -> EconomyReportInputs:
        self.rerun_reads.append((request, (baseline, reform)))
        if self.inputs_failure is not None:
            raise self.inputs_failure
        return EconomyReportInputs(
            catalog=self.catalog,
            baseline=SimulationInputs(choice=baseline.choice, reform={}),
            # Current law sets no values, on either side.
            reform=SimulationInputs(
                choice=reform.choice,
                reform=REFORM
                if reform.choice.policy_id or reform.choice.dynamic_id
                else {},
            ),
        )

    def read_simulation_inputs(
        self, request: EconomyRequest, choice: SimulationChoice
    ) -> EconomySimulationInputs:
        if self.inputs_failure is not None:
            self.simulation_reads.append((request, choice))
            raise self.inputs_failure
        return super().read_simulation_inputs(request, choice)

    def read_window_rerun_inputs(
        self,
        request: EconomyRequest,
        *,
        baseline: SimulationChoice,
        reform: SimulationChoice,
    ) -> BudgetWindowInputs:
        self.rerun_reads.append((request, (baseline, reform)))
        if self.inputs_failure is not None:
            raise self.inputs_failure
        return BudgetWindowInputs(
            catalog=self.catalog,
            baseline=SimulationInputs(choice=baseline, reform={}),
            reform=SimulationInputs(choice=reform, reform=REFORM),
        )

    def create_window_rerun(self, rerun: NewWindowRerun) -> FoundBudgetWindow:
        if self.rerun_failure is not None:
            raise self.rerun_failure
        self.windows.append(rerun)
        # As the store does, a recalculating re-run joins nothing.
        if self.joined_window is not None and not rerun.recalculate:
            return self.joined_window
        return FoundBudgetWindow(
            report_id=rerun.report_id,
            report_inserted=False,
            window_run=FoundWindowRun(
                id=rerun.window_run_id, inserted=True, status=ReportRunStatus.PENDING
            ),
            years=tuple(
                FoundWindowYear(
                    year=window_year.year,
                    report_run_id=window_year.report_run_id,
                    baseline=FoundSide(
                        simulation_id=window_year.baseline.simulation_id,
                        simulation_run_id=window_year.baseline.simulation_run_id,
                        run_inserted=True,
                    ),
                    reform=FoundSide(
                        simulation_id=window_year.reform.simulation_id,
                        simulation_run_id=window_year.reform.simulation_run_id,
                        run_inserted=True,
                    ),
                )
                for window_year in rerun.years
            ),
        )

    def create_report_rerun(self, rerun: NewReportRerun) -> FoundReportRun:
        if self.rerun_failure is not None:
            raise self.rerun_failure
        self.report_reruns.append(rerun)
        return self._report_rerun_run(rerun)

    def create_report_rerun_with_cliffs(
        self, rerun: NewReportRerun, cliffs: ProposedCliffs
    ) -> FoundReportRerun:
        if self.cliff_failure is not None:
            raise self.cliff_failure
        run = self.create_report_rerun(rerun)
        assert run.reform_simulation_run_id is not None
        return FoundReportRerun(
            run=run,
            cliffs=self.found_cliffs(
                cliffs,
                baseline_simulation_run_id=run.baseline_simulation_run_id,
                reform_simulation_run_id=run.reform_simulation_run_id,
            ),
        )

    def _report_rerun_run(self, rerun: NewReportRerun) -> FoundReportRun:
        # As the store does, a forced re-run joins nothing.
        if self.joined_report_run is not None and not rerun.forced:
            return self.joined_report_run
        return FoundReportRun(
            id=rerun.run_id,
            inserted=True,
            status=ReportRunStatus.PENDING,
            baseline_simulation_run_id=self.joined_side_runs.get(
                "baseline", rerun.baseline.simulation_run_id
            ),
            reform_simulation_run_id=self.joined_side_runs.get(
                "reform",
                rerun.baseline.simulation_run_id
                if self.one_run_on_both_sides
                else rerun.reform.simulation_run_id,
            ),
        )

    def create_simulation_rerun(self, rerun: NewSimulationRerun) -> FoundSimulationRun:
        if self.rerun_failure is not None:
            raise self.rerun_failure
        self.simulation_reruns.append(rerun)
        if self.joined_simulation_run is not None:
            return self.joined_simulation_run
        return FoundSimulationRun(
            id=rerun.run_id, inserted=True, status=SimulationStatus.PENDING
        )


class UnusedAdvancer:
    """A window advancer a test of a single-year re-run never expects to be used."""

    def advance_window(self, window_run_id: UUID, **_: Any) -> NoReturn:
        msg = f"a single-year re-run advanced window {window_run_id}"
        raise AssertionError(msg)


# How long the re-run service waits for Modal to accept a window's year
# starts: long enough that only a start that never finishes runs it out. The
# re-run tests read what each year's call carries, and the 50 ms wait the
# budget-window submission tests use to see a year deferred would let any
# pause of the test process, such as a garbage collection, defer one.
RERUN_YEAR_START_WAIT_SECONDS = 5.0


def rerun_service(  # the store, then each seam a test may replace
    store: FakeRerunStore,
    *,
    workers: FakeWorkers | None = None,
    caller: FakeCaller | None = None,
    advancer: FakeAdvancer | None = None,
    household_reports: HouseholdReportReruns | None = None,
) -> EconomyRerunService:
    return EconomyRerunService(
        household_reports=household_reports,
        windows=advancer or UnusedAdvancer(),
        store=store,
        workers=workers or FakeWorkers(),
        caller=caller or FakeCaller(),
        settings=ServiceSettings(
            environment="staging",
            modal_environment="staging",
        ),
        call_start_timeout_seconds=RERUN_YEAR_START_WAIT_SECONDS,
        new_id=numbered_ids(),
        clock=lambda: CREATED_AT,
    )
