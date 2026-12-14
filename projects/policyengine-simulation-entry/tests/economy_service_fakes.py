"""Fakes of the economy submission service's store, manifest and Modal calls.

The store's own reads and writes are tested against PostgreSQL in the
persistence library; here a fake records what the service asks of it.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from itertools import count
from typing import TYPE_CHECKING, Any
from uuid import UUID

from economy_fixtures import economy_manifest
from policyengine_simulation_entry.economy_api_models import (
    EconomyReportRequest,
    EconomySimulationRequest,
)
from policyengine_simulation_entry.economy_submissions import (
    EconomySubmissionService,
    ServiceSettings,
)
from policyengine_simulation_entry.economy_workers import (
    EconomyWorker,
    economy_worker,
)
from policyengine_simulation_persistence import (
    CatalogDataset,
    CatalogRegion,
    EconomyCatalogRows,
    EconomyReportInputs,
    EconomyReportState,
    EconomySimulationInputs,
    EconomySimulationState,
    FoundCliffCalculation,
    FoundCliffs,
    FoundEconomyReport,
    FoundEconomySimulation,
    FoundReportRun,
    FoundSide,
    FoundSimulationRun,
    ReportRunStatus,
    SimulationInputs,
    SimulationStatus,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

    from policyengine_simulation_contract.stage12_manifest import V2WorkerVersion
    from policyengine_simulation_entry.requested_versions import RequestedVersions
    from policyengine_simulation_persistence import (
        EconomyRequest,
        KeyedEconomyReport,
        KeyedEconomySimulation,
        ProposedCliffs,
        SimulationChoice,
    )

CATALOG_VERSION_ID = UUID("00000000-0000-4000-8000-0000000000c1")
MODEL_ID = UUID("00000000-0000-4000-8000-0000000000c2")
REGION_ID = UUID("00000000-0000-4000-8000-0000000000c3")
DATASET_ID = UUID("00000000-0000-4000-8000-0000000000c4")
POLICY_ID = UUID("00000000-0000-4000-8000-0000000000c5")
DYNAMIC_ID = UUID("00000000-0000-4000-8000-0000000000c6")
# A side whose simulation run another request inserted, which a report joins.
REUSED = FoundSide(
    simulation_id=UUID("00000000-0000-4000-8000-0000000000d1"),
    simulation_run_id=UUID("00000000-0000-4000-8000-0000000000d2"),
    run_inserted=False,
)
CREATED_AT = datetime(2026, 11, 12, 15, tzinfo=UTC)
CTC_AMOUNT = "gov.irs.credits.ctc.amount.base[0].amount"
REFORM = {CTC_AMOUNT: {"2026-01-01.2200-12-31": 3_000}}
CATALOG = EconomyCatalogRows(
    catalog_version_id=CATALOG_VERSION_ID,
    model_id=MODEL_ID,
    region=CatalogRegion(id=REGION_ID, code="us", default_dataset_id=DATASET_ID),
    dataset=CatalogDataset(id=DATASET_ID, name="populace_us_2024"),
)
REPORT_BODY: dict[str, Any] = {
    "country": "us",
    "report_type": "economy",
    "label": "A larger child tax credit",
    "description": "Raises the credit to $3,000",
    "year": 2026,
    "region_code": "us",
    "baseline": {"policy_id": None, "dynamic_id": None},
    "reform": {"policy_id": str(POLICY_ID), "dynamic_id": str(DYNAMIC_ID)},
    "include_cliffs": True,
    "spm": {"geography_kind": "national"},
}
SIMULATION_BODY: dict[str, Any] = {
    "country": "us",
    "simulation_type": "economy",
    "year": 2026,
    "region_code": "us",
    "policy_id": str(POLICY_ID),
    "dynamic_id": None,
}


def report_request(**changes: Any) -> EconomyReportRequest:
    """Return the report body's request, asking for no cliffs unless told to."""
    return EconomyReportRequest.model_validate(
        {**REPORT_BODY, "include_cliffs": False, **changes}
    )


def simulation_request(**changes: Any) -> EconomySimulationRequest:
    return EconomySimulationRequest.model_validate({**SIMULATION_BODY, **changes})


class FakeWorkers:
    """The requested worker's economy functions, or the lookup's failure.

    ``worker_version`` is the manifest's default worker; without it, the
    economy fixtures' worker.
    """

    def __init__(
        self,
        failure: Exception | None = None,
        *,
        worker_version: V2WorkerVersion | None = None,
    ) -> None:
        self.failure = failure
        self.worker_version = worker_version

    def worker(self, country: str, requested: RequestedVersions) -> EconomyWorker:
        if self.failure is not None:
            raise self.failure
        return economy_worker(economy_manifest(self.worker_version), country, requested)


def created_report(report: KeyedEconomyReport) -> FoundEconomyReport:
    """Answer a report as created with every ID the request proposed.

    Both sides name one simulation and run when their keys are one.
    """
    definition = report.definition
    baseline = report.baseline
    same_simulation = (
        definition.simulation("baseline").definition_key
        == definition.simulation("reform").definition_key
    )
    reform = baseline if same_simulation else report.reform
    sides = [
        FoundSide(
            simulation_id=side.simulation_id,
            simulation_run_id=side.simulation_run_id,
            run_inserted=True,
        )
        for side in (baseline, reform)
    ]
    return FoundEconomyReport(
        report_id=report.report_id,
        report_inserted=True,
        run=FoundReportRun(
            id=report.run_id,
            inserted=True,
            status=ReportRunStatus.PENDING,
            baseline_simulation_run_id=sides[0].simulation_run_id,
            reform_simulation_run_id=sides[1].simulation_run_id,
        ),
        baseline=sides[0],
        reform=sides[1],
    )


@dataclass
class FakeStore:
    """Records what the service asks of the database, and answers as told.

    ``claimed`` marks the run as claimed by its coordinator or function: a
    failure write then changes nothing. A report or simulation the service
    finds or creates by key is answered ``found_report`` or
    ``found_simulation`` when given, and otherwise as created with the IDs
    the request proposed (one simulation when both sides have one key).
    """

    catalog: EconomyCatalogRows = CATALOG
    read_failure: Exception | None = None
    create_failure: Exception | None = None
    record_failure: Exception | None = None
    fail_failure: Exception | None = None
    claimed: bool = False
    stored_report: EconomyReportState | None = None
    stored_simulation: EconomySimulationState | None = None
    # The catalog's local-area dataset a report read calculates on, when
    # asked for one.
    local_area_dataset: CatalogDataset | None = None
    report_reads: list[tuple[EconomyRequest, Any]] = field(default_factory=list)
    # The local-area dataset each report read was asked for, or None.
    local_area_reads: list[str | None] = field(default_factory=list)
    simulation_reads: list[tuple[EconomyRequest, Any]] = field(default_factory=list)
    reports: list[KeyedEconomyReport] = field(default_factory=list)
    simulations: list[KeyedEconomySimulation] = field(default_factory=list)
    found_report: FoundEconomyReport | None = None
    found_simulation: FoundEconomySimulation | None = None
    recorded_calls: list[tuple[UUID, str]] = field(default_factory=list)
    failed_runs: list[tuple[UUID, tuple[UUID, ...], str]] = field(default_factory=list)
    # Each simulation run's cliff calculation that hasn't failed, by run, as
    # the store finds it; a request's new ones are added as it creates them,
    # so an identical request joins them.
    cliff_calculations: dict[UUID, FoundCliffCalculation] = field(default_factory=dict)
    # Raised by a create asking for cliffs, which then writes nothing.
    cliff_failure: Exception | None = None
    # Each request's proposed cliff calculation IDs, by simulation run.
    cliff_requests: list[dict[UUID, UUID]] = field(default_factory=list)
    recorded_cliff_calls: list[tuple[UUID, str]] = field(default_factory=list)
    failed_cliff_calculations: list[tuple[UUID, str]] = field(default_factory=list)

    def read_report_inputs(
        self,
        request: EconomyRequest,
        *,
        baseline: SimulationChoice,
        reform: SimulationChoice,
        local_area_dataset_name: str | None = None,
    ) -> EconomyReportInputs:
        self.report_reads.append((request, (baseline, reform)))
        self.local_area_reads.append(local_area_dataset_name)
        if self.read_failure is not None:
            raise self.read_failure
        inputs = EconomyReportInputs(
            catalog=self.catalog,
            baseline=SimulationInputs(choice=baseline, reform={}),
            # Current law sets no values, on either side.
            reform=SimulationInputs(
                choice=reform,
                reform=REFORM if reform.policy_id or reform.dynamic_id else {},
            ),
        )
        if local_area_dataset_name is None or self.local_area_dataset is None:
            return inputs
        return replace(
            inputs, catalog=replace(self.catalog, dataset=self.local_area_dataset)
        )

    def read_simulation_inputs(
        self, request: EconomyRequest, choice: SimulationChoice
    ) -> EconomySimulationInputs:
        self.simulation_reads.append((request, choice))
        if self.read_failure is not None:
            raise self.read_failure
        return EconomySimulationInputs(
            catalog=self.catalog,
            simulation=SimulationInputs(choice=choice, reform=REFORM),
        )

    def read_report(self, report_id: UUID) -> EconomyReportState | None:
        if self.read_failure is not None:
            raise self.read_failure
        stored = self.stored_report
        return stored if stored is not None and stored.id == report_id else None

    def read_simulation(self, simulation_id: UUID) -> EconomySimulationState | None:
        if self.read_failure is not None:
            raise self.read_failure
        stored = self.stored_simulation
        return stored if stored is not None and stored.id == simulation_id else None

    def find_or_create_report(self, report: KeyedEconomyReport) -> FoundEconomyReport:
        if self.create_failure is not None:
            raise self.create_failure
        if report.cliffs is not None and self.cliff_failure is not None:
            raise self.cliff_failure
        self.reports.append(report)
        found = self.found_report or created_report(report)
        if report.cliffs is None:
            return found
        return replace(
            found,
            cliffs=self.found_cliffs(
                report.cliffs,
                baseline_simulation_run_id=found.baseline.simulation_run_id,
                reform_simulation_run_id=found.reform.simulation_run_id,
            ),
        )

    def find_or_create_simulation(
        self, simulation: KeyedEconomySimulation
    ) -> FoundEconomySimulation:
        if self.create_failure is not None:
            raise self.create_failure
        self.simulations.append(simulation)
        if self.found_simulation is not None:
            return self.found_simulation
        return FoundEconomySimulation(
            simulation_id=simulation.simulation_id,
            simulation_inserted=True,
            run=FoundSimulationRun(
                id=simulation.run_id,
                inserted=True,
                status=SimulationStatus.PENDING,
            ),
        )

    def record_report_call(
        self, report_run_id: UUID, modal_call_id: str
    ) -> ReportRunStatus | None:
        if self.record_failure is not None:
            raise self.record_failure
        self.recorded_calls.append((report_run_id, modal_call_id))
        return ReportRunStatus.RUNNING if self.claimed else ReportRunStatus.PENDING

    def fail_unstarted_report(
        self,
        report_run_id: UUID,
        simulation_run_ids: Sequence[UUID],
        error_message: str,
    ) -> bool:
        if self.fail_failure is not None:
            raise self.fail_failure
        if self.claimed:
            return False
        self.failed_runs.append(
            (report_run_id, tuple(simulation_run_ids), error_message)
        )
        return True

    def record_simulation_call(
        self, simulation_run_id: UUID, modal_call_id: str
    ) -> SimulationStatus | None:
        if self.record_failure is not None:
            raise self.record_failure
        self.recorded_calls.append((simulation_run_id, modal_call_id))
        return SimulationStatus.RUNNING if self.claimed else SimulationStatus.PENDING

    def fail_unstarted_simulation(
        self, simulation_run_id: UUID, error_message: str
    ) -> bool:
        if self.fail_failure is not None:
            raise self.fail_failure
        if self.claimed:
            return False
        self.failed_runs.append((simulation_run_id, (), error_message))
        return True

    def found_cliffs(
        self,
        proposed: ProposedCliffs,
        *,
        baseline_simulation_run_id: UUID,
        reform_simulation_run_id: UUID,
    ) -> FoundCliffs:
        """Find or create each side's run's cliff calculation, as the store does."""
        proposed_by_run = {baseline_simulation_run_id: proposed.baseline_id}
        proposed_by_run.setdefault(reform_simulation_run_id, proposed.reform_id)
        self.cliff_requests.append(proposed_by_run)
        found: dict[UUID, FoundCliffCalculation] = {}
        for simulation_run_id, proposed_id in proposed_by_run.items():
            existing = self.cliff_calculations.get(simulation_run_id)
            if existing is not None:
                found[simulation_run_id] = existing
                continue
            found[simulation_run_id] = FoundCliffCalculation(
                id=proposed_id,
                simulation_run_id=simulation_run_id,
                inserted=True,
                status=SimulationStatus.PENDING,
            )
            self.cliff_calculations[simulation_run_id] = replace(
                found[simulation_run_id], inserted=False
            )
        return FoundCliffs(
            baseline=found[baseline_simulation_run_id],
            reform=found[reform_simulation_run_id],
        )

    def record_cliff_call(
        self, cliff_result_id: UUID, modal_call_id: str
    ) -> SimulationStatus | None:
        if self.record_failure is not None:
            raise self.record_failure
        self.recorded_cliff_calls.append((cliff_result_id, modal_call_id))
        return SimulationStatus.RUNNING if self.claimed else SimulationStatus.PENDING

    def fail_unstarted_cliff_calculation(
        self, cliff_result_id: UUID, error_message: str
    ) -> bool:
        if self.fail_failure is not None:
            raise self.fail_failure
        if self.claimed:
            return False
        self.failed_cliff_calculations.append((cliff_result_id, error_message))
        return True


@dataclass
class FakeCaller:
    """Starts calls by recording them; ``failure`` is raised instead when set.

    ``hang`` makes a start wait until the service stops waiting for it.
    ``cliff_failure`` is raised by a cliff calculation's start alone.
    """

    failure: Exception | None = None
    hang: bool = False
    cliff_failure: Exception | None = None
    cliff_calculations: list[tuple[EconomyWorker, dict, dict, Any]] = field(
        default_factory=list
    )
    report_runs: list[tuple[EconomyWorker, dict, dict, Any]] = field(
        default_factory=list
    )
    simulation_runs: list[tuple[EconomyWorker, dict, dict, Any]] = field(
        default_factory=list
    )

    async def start_report_run(
        self,
        worker: EconomyWorker,
        report_payload: dict[str, Any],
        context_payload: dict[str, Any],
        *,
        observability_context: dict[str, Any] | None,
    ) -> str:
        await self._maybe_fail()
        self.report_runs.append(
            (worker, report_payload, context_payload, observability_context)
        )
        return "fc-coordinator"

    async def start_simulation_run(
        self,
        worker: EconomyWorker,
        simulation_payload: dict[str, Any],
        context_payload: dict[str, Any],
        *,
        observability_context: dict[str, Any] | None,
    ) -> str:
        await self._maybe_fail()
        self.simulation_runs.append(
            (worker, simulation_payload, context_payload, observability_context)
        )
        return "fc-worker"

    async def start_cliff_calculation(
        self,
        worker: EconomyWorker,
        simulation_payload: dict[str, Any],
        context_payload: dict[str, Any],
        *,
        observability_context: dict[str, Any] | None,
    ) -> str:
        if self.cliff_failure is not None:
            raise self.cliff_failure
        self.cliff_calculations.append(
            (worker, simulation_payload, context_payload, observability_context)
        )
        return f"fc-cliffs-{len(self.cliff_calculations)}"

    async def _maybe_fail(self) -> None:
        if self.hang:
            await asyncio.sleep(60)
        if self.failure is not None:
            raise self.failure


def numbered_ids():
    """Return a function giving 00…01, 00…02 and so on, in order."""
    numbers = count(1)
    return lambda: UUID(int=next(numbers))


def service(
    store: FakeStore,
    *,
    workers: FakeWorkers | None = None,
    caller: FakeCaller | None = None,
) -> EconomySubmissionService:
    return EconomySubmissionService(
        store=store,
        workers=workers or FakeWorkers(),
        caller=caller or FakeCaller(),
        settings=ServiceSettings(
            environment="staging",
            modal_environment="staging",
        ),
        call_start_timeout_seconds=0.05,
        new_id=numbered_ids(),
        clock=lambda: CREATED_AT,
    )
