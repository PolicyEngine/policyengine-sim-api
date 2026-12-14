"""Create economy reports and simulations, and start the calls that calculate them.

A report submission names a region, a year and each side's stored policy
and dynamic, and runs on the region's dataset, or, with ``data_source``, on
the bundle's local-area dataset. Identical submissions, together or apart,
end on the same simulation, report and run rows (C1 · 24). The service:

1. finds the economy functions for the country of the v2 worker the request
   names by .py version, or of the manifest's default, and its bundle
   (``requested_versions``), and, for a report with ``data_source``, the
   local-area dataset its UK entry declares (``local_area_reports``);
2. reads, in one transaction, the country's catalog version for that
   worker's .py version, the region and its dataset (or the catalog's
   local-area dataset), and each side's policy and dynamic values;
3. finds or creates, in one transaction, each side's simulation and the
   report by their keys (the catalog's dataset name and region code, the
   year, the policies, dynamics and SPM selection), then the report's run
   on the worker's versions that hasn't failed and wasn't forced, which it
   joins, or else each simulation's run on those versions and a new report
   run naming them (``keyed_economy_records``). The report stores only the
   SPM selection of the request's options (answer 4);
4. starts the coordinator's call with ``spawn`` only for a report run its
   own transaction inserted, passing the report and its run IDs, then
   records the call's ID while the report run is still pending with none
   (the coordinator may have claimed it already). When Modal refuses the
   call, or does not confirm it in time, it fails the report run at once
   instead, under the same condition, and leaves the simulation runs
   pending: another report run may name them, and the next coordinator
   that does starts them. A run the coordinator claimed meanwhile, because
   Modal accepted the call after all, is left as it is and answered
   ``pending``. A joined report run gets no call and is answered with its
   status as read;
5. for a report asking for cliffs (``include_cliffs``, never stored or
   keyed), finds or creates, in step 3's transaction, the cliff calculation
   of each simulation run the report run names, created or joined, and
   starts only those it created, before step 4's call
   (``cliff_calculation_starts``).

A standalone simulation is found or created by key and started the same
way, with one simulation run calculated by the country's simulation
function.

Whatever is missing or cannot be calculated is refused in steps 1 and 2,
before anything is written. The coordinator and the simulation functions
then claim their runs and record their results or failures; the stuck-run
sweep fails a pending run no call was recorded for.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Protocol
from uuid import UUID, uuid4

from policyengine_simulation_contract.report_type import SINGLE_YEAR_REPORT_TYPE
from policyengine_simulation_contract.stage12_execution import ReportRunIds
from policyengine_simulation_observability.log_records import (
    database_row_attributes,
    log_extra,
)
from policyengine_simulation_persistence import (
    EconomyRecordOutcomeUnknownError,
    EconomyRecordReferenceError,
    EconomyReportDefinition,
    EconomyRequest,
    EconomySimulationDefinition,
    KeyedEconomyReport,
    KeyedEconomySimulation,
    ProposedCliffs,
    ProposedSide,
    ReportRunStatus,
    SharedRowNotSettledError,
    SimulationChoice,
    SimulationStatus,
)
from sqlalchemy.exc import SQLAlchemyError

from policyengine_simulation_entry.cliff_calculation_starts import (
    CliffCalculationRuns,
    CliffCalculationStarts,
)
from policyengine_simulation_entry.economy_api_models import (
    EconomyReportCreated,
    EconomySimulationCreated,
)
from policyengine_simulation_entry.economy_calculation_inputs import (
    CallOrigin,
    report_run_calculation,
    simulation_run_calculation,
)
from policyengine_simulation_entry.economy_requests import (
    PreparedEconomyReport,
    calculation_scope,
    economy_request_for,
    report_created,
    stored_options,
)
from policyengine_simulation_entry.economy_submission_errors import (
    RECORD_TABLES,
    REQUEST_BODY,
    EconomySubmissionOutcomeUnknownError,
    EconomySubmissionRefusedError,
    EconomySubmissionUnavailableError,
    RecordName,
    RefusalSource,
    call_refused,
    read_refusal,
    reference_refusal,
)
from policyengine_simulation_entry.economy_workers import (
    EconomyWorkerUnavailableError,
)
from policyengine_simulation_entry.household_workers import (
    VersionManifestUnavailableError,
)
from policyengine_simulation_entry.local_area_reports import local_area_dataset_name
from policyengine_simulation_entry.requested_versions import (
    RequestedVersionsRefusedError,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from policyengine_simulation_persistence import (
        EconomyReportInputs,
        EconomyReportState,
        EconomySimulationInputs,
        EconomySimulationState,
        FoundCliffs,
        FoundEconomyReport,
        FoundEconomySimulation,
    )

    from policyengine_simulation_entry.economy_api_models import (
        EconomyReportRequest,
        EconomySimulationRequest,
        PolicyChoice,
        ReportCliffs,
    )
    from policyengine_simulation_entry.economy_calculation_inputs import (
        CalculationScope,
        RunCalculation,
    )
    from policyengine_simulation_entry.economy_workers import (
        EconomyRunCaller,
        EconomyWorker,
        EconomyWorkerSource,
    )
    from policyengine_simulation_entry.requested_versions import RequestedVersions

logger = logging.getLogger(__name__)

# How long a submission waits for Modal to accept the run's call before
# failing the run.
CALL_START_TIMEOUT_SECONDS = 10.0


class EconomyRuns(CliffCalculationRuns, Protocol):
    """The economy reads and writes (``EconomyRunStore``), cliff calculations' too."""

    def read_report_inputs(
        self,
        request: EconomyRequest,
        *,
        baseline: SimulationChoice,
        reform: SimulationChoice,
        local_area_dataset_name: str | None = None,
    ) -> EconomyReportInputs:
        """Read a report's catalog rows and both sides' values.

        With ``local_area_dataset_name``, the report is read on the catalog's
        local-area dataset, which must have that name.
        """
        ...

    def read_simulation_inputs(
        self, request: EconomyRequest, choice: SimulationChoice
    ) -> EconomySimulationInputs:
        """Read a standalone simulation's catalog rows and values."""
        ...

    def find_or_create_report(self, report: KeyedEconomyReport) -> FoundEconomyReport:
        """Find the report by key, with its run, or create them."""
        ...

    def find_or_create_simulation(
        self, simulation: KeyedEconomySimulation
    ) -> FoundEconomySimulation:
        """Find the simulation by key, with its run, or create them."""
        ...

    def record_report_call(
        self, report_run_id: UUID, modal_call_id: str
    ) -> ReportRunStatus | None:
        """Record the report run's call ID while it is pending with none."""
        ...

    def fail_unstarted_report(
        self,
        report_run_id: UUID,
        simulation_run_ids: Sequence[UUID],
        error_message: str,
    ) -> bool:
        """Fail the report run, and its new simulation runs, while unstarted."""
        ...

    def record_simulation_call(
        self, simulation_run_id: UUID, modal_call_id: str
    ) -> SimulationStatus | None:
        """Record the simulation run's call ID while it is pending with none."""
        ...

    def fail_unstarted_simulation(
        self, simulation_run_id: UUID, error_message: str
    ) -> bool:
        """Fail the simulation run while it is pending with no call ID."""
        ...

    def read_report(self, report_id: UUID) -> EconomyReportState | None:
        """Return the report with its newest run."""
        ...

    def read_simulation(self, simulation_id: UUID) -> EconomySimulationState | None:
        """Return the simulation with its newest run."""
        ...


@dataclass(frozen=True)
class ServiceSettings:
    """The deployment the service runs in.

    ``environment`` labels the calls' artifacts, and ``modal_environment``
    holds the v2 workers.
    """

    environment: str
    modal_environment: str


def _database_unavailable() -> EconomySubmissionUnavailableError:
    return EconomySubmissionUnavailableError(
        code="database_unavailable", detail="The simulation database could not be read."
    )


def simulation_choice(policy: PolicyChoice) -> SimulationChoice:
    """Return a request side's stored policy and dynamic."""
    return SimulationChoice(policy_id=policy.policy_id, dynamic_id=policy.dynamic_id)


class EconomySubmissionService[Store: EconomyRuns = EconomyRuns]:
    """Create economy reports and simulations, and start their calls.

    The database and the manifest are read on threads, so the event loop
    never waits on them. ``Store`` is the store's type: a subclass that
    reads more of the database names a protocol with more methods.
    """

    def __init__(  # noqa: PLR0913  # each seam tests replace
        self,
        *,
        store: Store,
        workers: EconomyWorkerSource,
        caller: EconomyRunCaller,
        settings: ServiceSettings,
        call_start_timeout_seconds: float = CALL_START_TIMEOUT_SECONDS,
        new_id: Callable[[], UUID] = uuid4,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        """Use these seams; tests replace each of them."""
        self._store = store
        self._workers = workers
        self._caller = caller
        self._settings = settings
        self._call_start_timeout_seconds = call_start_timeout_seconds
        self._new_id = new_id
        self._clock = clock
        self._cliff_starts = CliffCalculationStarts(
            store=store,
            caller=caller,
            call_start_timeout_seconds=call_start_timeout_seconds,
        )

    async def submit_report(
        self,
        request: EconomyReportRequest,
        *,
        request_id: str,
        observability_context: dict[str, Any] | None,
    ) -> EconomyReportCreated:
        """Create the report and its runs and start its coordinator.

        Raise EconomySubmissionRefusedError (400) or
        EconomySubmissionUnprocessableError (422) before writing anything;
        EconomySubmissionUnavailableError (503) when the manifest or
        database cannot be read, or, naming the report, when Modal doesn't
        confirm the call and the report run was failed; and
        EconomySubmissionOutcomeUnknownError (500) when the create's commit
        failed after its rows were inserted. A report asking for cliffs
        writes its runs' cliff calculations with them, and starts the new
        ones before the coordinator.
        """
        prepared = await self._prepare_report(request)
        worker, inputs, scope = prepared.worker, prepared.inputs, prepared.scope
        found = await self._create(
            "report", lambda: self._store.find_or_create_report(prepared.keyed)
        )
        cliffs = None
        if found.cliffs is not None:
            cliffs = await self._start_cliffs(
                worker,
                scope,
                request_id,
                found=found.cliffs,
                baseline_policy=inputs.baseline.reform,
                reform_policy=inputs.reform.reform,
                observability_context=observability_context,
            )
        status = found.run.status
        if found.run.inserted:
            calculation = report_run_calculation(
                worker,
                scope,
                self._origin(request_id),
                run_ids=ReportRunIds(
                    report_run_id=found.run.id,
                    baseline_simulation_run_id=found.baseline.simulation_run_id,
                    reform_simulation_run_id=found.reform.simulation_run_id,
                ),
                baseline_policy=inputs.baseline.reform,
                reform_policy=inputs.reform.reform,
                report_type=SINGLE_YEAR_REPORT_TYPE,
            )
            status = await self._start_report_run(
                worker,
                calculation,
                report_id=found.report_id,
                run_id=found.run.id,
                new_simulation_run_ids=(),
                observability_context=observability_context,
            )
        return report_created(found, status).model_copy(update={"cliffs": cliffs})

    async def _prepare_report(
        self, request: EconomyReportRequest
    ) -> PreparedEconomyReport:
        """Read and check what the report request names, writing nothing.

        Steps 1 and 2 (the module's): return the report the request names,
        keyed, with the IDs it proposes, and what its run is calculated
        from. Raise as ``submit_report`` does before writing anything.
        """
        worker = await self._worker(request.country, request.requested_versions)
        area_dataset_name = local_area_dataset_name(request, worker)
        options = request.options()
        spm = options.get("spm")
        economy_request = economy_request_for(request, worker)
        inputs = await self._read_inputs(
            lambda: self._store.read_report_inputs(
                economy_request,
                baseline=simulation_choice(request.baseline),
                reform=simulation_choice(request.reform),
                local_area_dataset_name=area_dataset_name,
            ),
            request=economy_request,
        )
        scope = calculation_scope(request, worker, inputs.catalog, spm=spm)
        catalog = inputs.catalog
        keyed = KeyedEconomyReport(
            definition=EconomyReportDefinition(
                country=request.country,
                baseline=inputs.baseline.choice,
                reform=inputs.reform.choice,
                dataset_name=catalog.dataset.name,
                region_code=catalog.region.code,
                year=request.year,
                budget_window_size=None,
                spm=spm,
            ),
            report_id=self._new_id(),
            run_id=self._new_id(),
            baseline=self._proposed_side(),
            reform=self._proposed_side(),
            tax_benefit_model_id=catalog.model_id,
            population=catalog.population(request.year),
            versions=worker.versions,
            inputs=stored_options(options),
            cliffs=self._proposed_cliffs() if request.include_cliffs else None,
        )
        return PreparedEconomyReport(
            worker=worker, inputs=inputs, scope=scope, keyed=keyed
        )

    async def submit_simulation(
        self,
        request: EconomySimulationRequest,
        *,
        request_id: str,
        observability_context: dict[str, Any] | None,
    ) -> EconomySimulationCreated:
        """Create the simulation and its first run, and start the run's function.

        Raise the errors ``submit_report`` names, naming the simulation when
        its run was failed.
        """
        worker = await self._worker(request.country, request.requested_versions)
        economy_request = economy_request_for(request, worker)
        choice = SimulationChoice(
            policy_id=request.policy_id, dynamic_id=request.dynamic_id
        )
        inputs = await self._read_inputs(
            lambda: self._store.read_simulation_inputs(economy_request, choice),
            request=economy_request,
        )
        scope = calculation_scope(request, worker, inputs.catalog, spm=None)
        catalog = inputs.catalog
        keyed = KeyedEconomySimulation(
            definition=EconomySimulationDefinition(
                country=request.country,
                choice=inputs.simulation.choice,
                dataset_name=catalog.dataset.name,
                region_code=catalog.region.code,
                year=request.year,
                spm=None,
            ),
            simulation_id=self._new_id(),
            run_id=self._new_id(),
            population=catalog.population(request.year),
            versions=worker.versions,
        )
        found = await self._create(
            "simulation", lambda: self._store.find_or_create_simulation(keyed)
        )
        status = found.run.status
        if found.run.inserted:
            calculation = simulation_run_calculation(
                worker,
                scope,
                self._origin(request_id),
                simulation_run_id=found.run.id,
                policy=inputs.simulation.reform,
            )
            status = await self._start_simulation_run(
                worker,
                calculation,
                simulation_id=found.simulation_id,
                run_id=found.run.id,
                observability_context=observability_context,
            )
        return EconomySimulationCreated(
            simulation_id=found.simulation_id,
            simulation_run_id=found.run.id,
            status=status,
        )

    async def read_report(self, report_id: UUID) -> EconomyReportState | None:
        """Return the report with its newest run, or None when there is none.

        Raise EconomySubmissionUnavailableError when it cannot be read.
        """
        return await self._read_state(lambda: self._store.read_report(report_id))

    async def read_simulation(
        self, simulation_id: UUID
    ) -> EconomySimulationState | None:
        """Return the simulation with its newest run, or None when there is none.

        Raise EconomySubmissionUnavailableError when it cannot be read.
        """
        return await self._read_state(
            lambda: self._store.read_simulation(simulation_id)
        )

    async def _read_state[State](self, read: Callable[[], State]) -> State:
        try:
            return await asyncio.to_thread(read)
        except SQLAlchemyError as error:
            logger.warning(
                "economy_state_unreadable",
                extra=log_extra(error_type=type(error).__name__),
            )
            raise _database_unavailable() from None

    async def _start_cliffs(  # noqa: PLR0913  # what the calls calculate, then each side
        self,
        worker: EconomyWorker,
        scope: CalculationScope,
        request_id: str,
        *,
        found: FoundCliffs,
        baseline_policy: dict[str, Any],
        reform_policy: dict[str, Any],
        observability_context: dict[str, Any] | None,
    ) -> ReportCliffs:
        """Start the sides' cliff calculations the request inserted; answer each."""
        return await self._cliff_starts.start(
            worker,
            scope,
            self._origin(request_id),
            found=found,
            baseline_policy=baseline_policy,
            reform_policy=reform_policy,
            observability_context=observability_context,
        )

    def _proposed_cliffs(self) -> ProposedCliffs:
        """Return the IDs the sides' cliff calculations get if a create inserts them.

        One run on both sides gets one calculation, with the baseline's ID.
        """
        return ProposedCliffs(baseline_id=self._new_id(), reform_id=self._new_id())

    def _proposed_side(self) -> ProposedSide:
        """Return the IDs a side's rows get if this request inserts them."""
        return ProposedSide(
            simulation_id=self._new_id(), simulation_run_id=self._new_id()
        )

    def _origin(self, request_id: str) -> CallOrigin:
        return CallOrigin(
            environment=self._settings.environment,
            modal_environment=self._settings.modal_environment,
            request_id=request_id,
            created_at=self._clock(),
        )

    async def _worker(
        self, country: str, requested: RequestedVersions
    ) -> EconomyWorker:
        try:
            return await asyncio.to_thread(self._workers.worker, country, requested)
        except RequestedVersionsRefusedError as error:
            raise EconomySubmissionRefusedError(
                code=error.code, detail=str(error)
            ) from None
        except EconomyWorkerUnavailableError:
            raise EconomySubmissionRefusedError(
                code="no_economy_worker",
                detail=(
                    "The request's v2 worker cannot calculate economy runs for "
                    f"{country}."
                ),
            ) from None
        except VersionManifestUnavailableError as error:
            logger.warning(
                "economy_manifest_unavailable",
                extra=log_extra(error_type=type(error.__cause__).__name__),
            )
            raise EconomySubmissionUnavailableError(
                code="manifest_unavailable",
                detail="The v2 version manifest could not be read.",
            ) from None

    async def _read_inputs[Inputs](
        self,
        read: Callable[[], Inputs],
        *,
        request: EconomyRequest,
        source: RefusalSource = REQUEST_BODY,
    ) -> Inputs:
        """Run ``read`` on a thread; answer each refusal as ``source``'s error."""
        try:
            return await asyncio.to_thread(read)
        except SQLAlchemyError as error:
            logger.warning(
                "economy_inputs_unreadable",
                extra=log_extra(error_type=type(error).__name__),
            )
            raise _database_unavailable() from None
        except Exception as error:
            refusal = read_refusal(error, request, source)
            if refusal is None:
                raise
            raise refusal from None

    async def _create[Created](
        self,
        record: RecordName,
        create: Callable[[], Created],
        *,
        rerun: bool = False,
        source: RefusalSource = REQUEST_BODY,
    ) -> Created:
        """Create the rows; answer a refusal, an unknown outcome or an outage.

        Return what ``create`` returns. A commit that failed after the rows
        were inserted may have written them, so it is never answered as
        unavailable, which would tell the caller nothing was created.
        ``rerun`` says the rows are a stored record's new run, and ``source``
        what names a refused row.
        """
        try:
            return await asyncio.to_thread(create)
        except EconomyRecordReferenceError as error:
            raise reference_refusal(error, source) from None
        except EconomyRecordOutcomeUnknownError as error:
            # The route logs it, with the commit error's type.
            raise EconomySubmissionOutcomeUnknownError(
                record, error_type=type(error.__cause__).__name__, rerun=rerun
            ) from None
        # A run kept failing between a lookup's insert and its read; its
        # transaction wrote nothing, so the caller may ask again.
        except (SharedRowNotSettledError, SQLAlchemyError) as error:
            logger.warning(
                "economy_records_not_created",
                extra=log_extra(error_type=type(error).__name__),
            )
            raise _database_unavailable() from None

    async def _start_report_run(  # noqa: PLR0913  # the call, then the runs it calculates
        self,
        worker: EconomyWorker,
        calculation: RunCalculation,
        *,
        report_id: UUID,
        run_id: UUID,
        new_simulation_run_ids: Sequence[UUID],
        observability_context: dict[str, Any] | None,
        rerun: bool = False,
    ) -> ReportRunStatus:
        """Start the report run's coordinator and record its call, or fail the run.

        ``new_simulation_run_ids`` are the simulation runs created with the
        report run, which fail with it; ``rerun`` says the report existed
        before its new run.
        """
        try:
            call_id = await asyncio.wait_for(
                self._caller.start_report_run(
                    worker,
                    calculation.payload,
                    calculation.context,
                    observability_context=observability_context,
                ),
                timeout=self._call_start_timeout_seconds,
            )
        # Modal raises its own errors; any of them, or the timeout, means the
        # call was not confirmed, and the run is failed unless it has started.
        except Exception as error:  # noqa: BLE001  # every unconfirmed call is answered alike
            failed = await self._fail_unconfirmed(
                "report",
                report_id,
                error,
                lambda message: self._store.fail_unstarted_report(
                    run_id, new_simulation_run_ids, message
                ),
            )
            if failed:
                refused = call_refused(
                    "report", report_id, rerun_id=run_id if rerun else None
                )
                raise refused from None
            return ReportRunStatus.PENDING
        status = await self._record_call(
            "report",
            report_id,
            lambda: self._store.record_report_call(run_id, call_id),
        )
        return ReportRunStatus.PENDING if status is None else ReportRunStatus(status)

    async def _start_simulation_run(  # noqa: PLR0913  # the call, then the run it calculates
        self,
        worker: EconomyWorker,
        calculation: RunCalculation,
        *,
        simulation_id: UUID,
        run_id: UUID,
        observability_context: dict[str, Any] | None,
        rerun: bool = False,
    ) -> SimulationStatus:
        """Start the simulation run's function and record its call, or fail the run.

        ``rerun`` says the simulation existed before its new run.
        """
        try:
            call_id = await asyncio.wait_for(
                self._caller.start_simulation_run(
                    worker,
                    calculation.payload,
                    calculation.context,
                    observability_context=observability_context,
                ),
                timeout=self._call_start_timeout_seconds,
            )
        # As for a report run: any error or the timeout leaves it unconfirmed.
        except Exception as error:  # noqa: BLE001  # every unconfirmed call is answered alike
            failed = await self._fail_unconfirmed(
                "simulation",
                simulation_id,
                error,
                lambda message: self._store.fail_unstarted_simulation(run_id, message),
            )
            if failed:
                refused = call_refused(
                    "simulation", simulation_id, rerun_id=run_id if rerun else None
                )
                raise refused from None
            return SimulationStatus.PENDING
        status = await self._record_call(
            "simulation",
            simulation_id,
            lambda: self._store.record_simulation_call(run_id, call_id),
        )
        return SimulationStatus.PENDING if status is None else SimulationStatus(status)

    async def _fail_unconfirmed(
        self,
        record: RecordName,
        record_id: UUID,
        error: BaseException,
        fail: Callable[[str], bool],
    ) -> bool:
        """Fail the run of a call Modal didn't confirm, unless it has started.

        Return whether it was failed. Modal may have accepted the call after
        the wait ended, and its function claimed the run first: the failure
        write then changes nothing. When the write itself fails, the run is
        left pending: the record exists, so it is answered as created, and
        the stuck-run sweep fails the run if no call ever claims it.
        """
        # The log names the error type only; its text could repeat request data.
        logger.error(
            "economy_call_unconfirmed",
            extra=log_extra(
                error_type=type(error).__name__,
                **database_row_attributes(RECORD_TABLES[record], record_id),
            ),
        )
        message = (
            f"modal_call_refused: Modal did not accept the {record}'s call "
            f"({type(error).__name__})."
        )
        try:
            return await asyncio.to_thread(fail, message)
        except SQLAlchemyError as write_error:
            logger.warning(
                "economy_run_not_failed",
                extra=log_extra(
                    error_type=type(write_error).__name__,
                    **database_row_attributes(RECORD_TABLES[record], record_id),
                ),
            )
            return False

    async def _record_call(
        self,
        record: RecordName,
        record_id: UUID,
        recording: Callable[[], ReportRunStatus | SimulationStatus | None],
    ) -> str | None:
        """Record the call's ID; when that fails, answer the run as created.

        The coordinator or function claims a pending run with no call ID
        itself, so the calculation goes ahead either way.
        """
        try:
            status = await asyncio.to_thread(recording)
        except SQLAlchemyError as error:
            logger.warning(
                "economy_call_not_recorded",
                extra=log_extra(
                    error_type=type(error).__name__,
                    **database_row_attributes(RECORD_TABLES[record], record_id),
                ),
            )
            return None
        return None if status is None else str(status)


# The request helpers moved to economy_requests; their names stay importable here.
__all__ = [
    "CALL_START_TIMEOUT_SECONDS",
    "EconomyRuns",
    "EconomySubmissionService",
    "ServiceSettings",
    "calculation_scope",
    "economy_request_for",
    "report_created",
    "simulation_choice",
    "stored_options",
]
