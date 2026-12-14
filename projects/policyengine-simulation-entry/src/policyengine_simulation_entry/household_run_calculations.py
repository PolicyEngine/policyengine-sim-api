"""Find or start extra calculations of a household report run's simulation runs.

An extra calculation calculates other variables of a household report
run's simulation run, or its household across axes, under the run's
household, policy, dynamic, year and versions. ``HouseholdRunCalculationService``:

1. reads, in one transaction, the stored report and the run, refusing an
   unknown report (404 ``unknown_report``), a report that is not a household
   report (422 ``household_calculations_not_available``), a run the report
   doesn't have (404 ``unknown_report_run``) and a run that failed (409
   ``report_run_failed``): the report is re-run first. A pending, running or
   succeeded run gets extra calculations, and one failing after they started
   doesn't stop them;
2. finds the household function for the country of the v2 worker the request
   names by .py version, or of the manifest's default
   (``requested_versions``), and refuses a run on other versions than that worker's
   (409 ``report_run_not_current``): the report is re-run first, so an
   extra calculation always matches its run;
3. reads, in one transaction, the stored household and each side's policy
   and dynamic values, as a household report's re-run does, and builds each
   distinct simulation run's household contract request, refusing what
   cannot be calculated located at the stored report;
4. finds, in one transaction, each run's extra calculation of the same
   variables and axes that hasn't failed, or inserts one pending with no
   Modal call (``find_or_insert_household_run_calculations``);
5. for each calculation it inserted, starts one household function call
   with the calculation's ID and request, then records the call's ID while
   it is still pending with none. When Modal refuses the call, or does not
   confirm it in time, it fails the calculation at once, under the same
   condition, and answers it failed, so the next identical request inserts
   another, as a cliff calculation is answered. A calculation it found gets
   no call, and is answered with its status as read.

Nothing is written before step 4. The household function claims the
calculation under its call and records the calculated household on it; the
stuck-run sweep fails one no call finishes.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any, Final, Protocol
from uuid import UUID, uuid4

from policyengine_simulation_observability.log_records import (
    database_row_attributes,
    log_extra,
)
from policyengine_simulation_persistence import (
    EconomyRecordOutcomeUnknownError,
    EconomyRecordReferenceError,
    HouseholdRunCalculationStore,
    NewHouseholdRunCalculation,
    ReportRunStatus,
    RunVersions,
    SharedRowNotSettledError,
    SimulationStatus,
    recorded_variables,
)
from sqlalchemy.exc import SQLAlchemyError

from policyengine_simulation_entry.economy_submission_errors import (
    STORED_REPORT,
    EconomyRecordNotFoundError,
    EconomyRerunConflictError,
    EconomySubmissionUnprocessableError,
    UnprocessableReason,
)
from policyengine_simulation_entry.household_report_calculations import (
    HouseholdReportSideInputs,
    household_run_calculation_request,
)
from policyengine_simulation_entry.household_report_reruns import (
    STATEMENT_TIMEOUT_MILLISECONDS,
    refusals_at_stored_report,
)
from policyengine_simulation_entry.household_report_submissions import (
    CALL_START_TIMEOUT_SECONDS,
    HouseholdInputReads,
    database_unavailable,
    read_report_inputs,
    requested_report_worker,
)
from policyengine_simulation_entry.household_run_calculation_api_models import (
    HouseholdRunCalculationsCreated,
    HouseholdRunCalculationState,
)
from policyengine_simulation_entry.household_workers import (
    ManifestHouseholdWorkers,
    ModalHouseholdFunctionCaller,
)
from policyengine_simulation_entry.rerunnable_records import (
    rerunnable_household_report,
)
from policyengine_simulation_entry.simulation_database import SimulationDatabase

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from policyengine_simulation_contract.household_execution import (
        HouseholdExecutionRequest,
    )
    from policyengine_simulation_persistence import (
        FoundHouseholdRunCalculation,
        HouseholdReportInputs,
        ReportSide,
        ReportWithRun,
        SideRun,
        StoredReportRun,
    )

    from policyengine_simulation_entry.config import Settings
    from policyengine_simulation_entry.economy_submission_errors import RecordName
    from policyengine_simulation_entry.entry_runtime import (
        SimulationDatabaseConnection,
    )
    from policyengine_simulation_entry.household_report_reruns import (
        StoredHouseholdReport,
    )
    from policyengine_simulation_entry.household_run_calculation_api_models import (
        HouseholdRunCalculationRequest,
    )
    from policyengine_simulation_entry.household_workers import (
        HouseholdRunCalculationCaller,
        HouseholdWorker,
        HouseholdWorkerSource,
    )

logger = logging.getLogger(__name__)

_REPORT: Final[RecordName] = "report"


class ReportRunNotFoundError(LookupError):
    """The report has no run of the ID a request names (404)."""

    def __init__(self, report_run_id: UUID) -> None:
        """Keep the run's ID."""
        super().__init__(f"no report run {report_run_id}")
        self.report_run_id = report_run_id


class HouseholdRunCalculationsOutcomeUnknownError(Exception):
    """The calculations may have been written, but that can't be confirmed.

    The commit failed after the rows were inserted, or after they were
    found. The route answers 500, which API v1 reads as rows that may
    exist, never a 503, which it reads as nothing created; an identical
    request finds them. No call was started.
    """

    def __init__(self, *, error_type: str) -> None:
        """Keep the commit error's type."""
        super().__init__("the extra calculations may have been created")
        self.error_type = error_type


class HouseholdRunCalculationRows(HouseholdInputReads, Protocol):
    """The reads and writes of extra calculations (``HouseholdRunCalculationStore``)."""

    def read_report_with_run(
        self, report_id: UUID, report_run_id: UUID
    ) -> ReportWithRun:
        """Read the stored report and its run together."""
        ...

    def find_or_create_calculations(
        self, proposed: Sequence[NewHouseholdRunCalculation]
    ) -> dict[UUID, FoundHouseholdRunCalculation]:
        """Find each run's calculation of its request, or insert it pending."""
        ...

    def record_calculation_call(
        self, calculation_id: UUID, modal_call_id: str
    ) -> SimulationStatus | None:
        """Record the calculation's call ID while it is pending with none."""
        ...

    def fail_unstarted_calculation(
        self, calculation_id: UUID, error_message: str
    ) -> bool:
        """Fail the calculation while it is pending with no call ID."""
        ...


def _not_a_household_report() -> EconomySubmissionUnprocessableError:
    return EconomySubmissionUnprocessableError(
        code="household_calculations_not_available",
        reasons=(
            UnprocessableReason(
                loc=("path", "report_id"),
                msg=(
                    "Only a household report's runs calculate a household, so "
                    "only they have extra calculations."
                ),
                type="household_calculations_not_available",
            ),
        ),
    )


def _axes_json(request: HouseholdRunCalculationRequest) -> list[Any] | None:
    """Return the request's axes as the contract writes them, or None for none."""
    if request.axes is None:
        return None
    return [[axis.model_dump(mode="json") for axis in group] for group in request.axes]


def _side_runs(
    stored: StoredHouseholdReport, run: StoredReportRun
) -> dict[ReportSide, SideRun]:
    """Return each side's simulation run the report run names.

    Raise ValueError for a run that names a side the report lacks, or none
    for one it has: a household report run names each side's run.
    """
    named = {"baseline": run.baseline, "reform": run.reform}
    side_runs: dict[ReportSide, SideRun] = {}
    for side in ("baseline", "reform"):
        side_run = named[side]
        if (side_run is None) != (side not in stored.sides):
            msg = f"report run {run.id} names its {side} run unlike its report"
            raise ValueError(msg)
        if side_run is not None:
            side_runs[side] = side_run
    return side_runs


class HouseholdRunCalculationService:
    """Find or start extra calculations of household report runs.

    The database and the manifest are read on threads, so the event loop
    never waits on them.
    """

    def __init__(
        self,
        *,
        store: HouseholdRunCalculationRows,
        workers: HouseholdWorkerSource,
        caller: HouseholdRunCalculationCaller,
        call_start_timeout_seconds: float = CALL_START_TIMEOUT_SECONDS,
        new_id: Callable[[], UUID] = uuid4,
    ) -> None:
        """Use these seams; tests replace each of them."""
        self._store = store
        self._workers = workers
        self._caller = caller
        self._call_start_timeout_seconds = call_start_timeout_seconds
        self._new_id = new_id

    async def create_calculations(
        self,
        report_id: UUID,
        report_run_id: UUID,
        request: HouseholdRunCalculationRequest,
        *,
        observability_context: dict[str, Any] | None,
    ) -> HouseholdRunCalculationsCreated:
        """Find or start each side's extra calculation of the report run.

        Raise EconomyRecordNotFoundError or ReportRunNotFoundError (404),
        EconomyRerunConflictError (409), EconomySubmissionUnprocessableError
        (422), or EconomySubmissionRefusedError (400) and
        EconomySubmissionUnavailableError (503) as a household report's
        re-run does, all before anything is written but a run deleted after
        its read (404); and HouseholdRunCalculationsOutcomeUnknownError
        (500) when the calculations' commit can't be confirmed.
        """
        stored, run = await self._read_report_run(report_id, report_run_id)
        if run.status is ReportRunStatus.FAILED:
            raise EconomyRerunConflictError(
                code="report_run_failed",
                detail=f"Report run {report_run_id} failed. Re-run the report first.",
            )
        side_runs = _side_runs(stored, run)
        worker = await requested_report_worker(
            self._workers, stored.country, request.requested_versions
        )
        current = RunVersions(
            country_package_version=worker.bundle.country_package_version,
            policyengine_version=worker.bundle.policyengine_version,
        )
        if run.versions != current:
            raise EconomyRerunConflictError(
                code="report_run_not_current",
                detail=(
                    f"Report run {report_run_id} calculated on other versions than "
                    f".py {current.policyengine_version} and its country "
                    "package. Re-run the report first."
                ),
            )
        inputs = await read_report_inputs(
            self._store,
            country=stored.country,
            household_id=stored.household_id,
            choices={
                side: definition.choice for side, definition in stored.sides.items()
            },
            worker=worker,
            source=STORED_REPORT,
        )
        variables = tuple(recorded_variables(request.variables))
        axes = _axes_json(request)
        proposed: dict[UUID, NewHouseholdRunCalculation] = {}
        requests: dict[UUID, HouseholdExecutionRequest] = {}
        for side, side_run in side_runs.items():
            run_id = side_run.simulation_run_id
            if run_id in proposed:
                # A policy compared with itself: both sides name one run.
                continue
            calculation_id = self._new_id()
            proposed[run_id] = NewHouseholdRunCalculation(
                id=calculation_id,
                simulation_run_id=run_id,
                simulation_id=side_run.simulation_id,
                variables=variables,
                axes=axes,
            )
            # Refused before anything is written.
            requests[run_id] = _calculation_request(
                inputs,
                side,
                calculation_id=calculation_id,
                year=stored.year,
                worker=worker,
                variables=variables,
                axes=axes,
            )
        found = await self._find_or_create(report_run_id, list(proposed.values()))
        states: dict[UUID, HouseholdRunCalculationState] = {}
        # The baseline's call is started first.
        for run_id in proposed:
            calculation = found[run_id]
            status = calculation.status
            if calculation.inserted:
                status = await self._start(
                    worker,
                    requests[run_id],
                    calculation_id=calculation.id,
                    observability_context=observability_context,
                )
            states[run_id] = HouseholdRunCalculationState(
                household_run_calculation_id=calculation.id,
                simulation_run_id=run_id,
                status=status,
            )
        reform = side_runs.get("reform")
        return HouseholdRunCalculationsCreated(
            report_id=report_id,
            report_run_id=report_run_id,
            baseline=states[side_runs["baseline"].simulation_run_id],
            reform=None if reform is None else states[reform.simulation_run_id],
        )

    async def _read_report_run(
        self, report_id: UUID, report_run_id: UUID
    ) -> tuple[StoredHouseholdReport, StoredReportRun]:
        """Read the stored household report and its run; refuse either missing."""
        try:
            read = await asyncio.to_thread(
                self._store.read_report_with_run, report_id, report_run_id
            )
        except SQLAlchemyError as error:
            logger.warning(
                "household_run_calculation_report_unreadable",
                extra=log_extra(error_type=type(error).__name__),
            )
            raise database_unavailable() from None
        if read.definition is None:
            raise EconomyRecordNotFoundError(_REPORT)
        if read.definition.kind != "household":
            raise _not_a_household_report()
        if read.run is None:
            raise ReportRunNotFoundError(report_run_id)
        return rerunnable_household_report(read.definition), read.run

    async def _find_or_create(
        self, report_run_id: UUID, proposed: list[NewHouseholdRunCalculation]
    ) -> dict[UUID, FoundHouseholdRunCalculation]:
        """Find or insert the calculations; a run deleted since its read is unknown."""
        try:
            return await asyncio.to_thread(
                self._store.find_or_create_calculations, proposed
            )
        except EconomyRecordReferenceError:
            raise ReportRunNotFoundError(report_run_id) from None
        except EconomyRecordOutcomeUnknownError as error:
            # The route logs it, with the commit error's type.
            raise HouseholdRunCalculationsOutcomeUnknownError(
                error_type=type(error.__cause__).__name__
            ) from None
        # A calculation kept failing between a lookup's insert and its read;
        # its transaction wrote nothing, so the caller may ask again.
        except (SharedRowNotSettledError, SQLAlchemyError) as error:
            logger.warning(
                "household_run_calculations_not_created",
                extra=log_extra(error_type=type(error).__name__),
            )
            raise database_unavailable() from None

    async def _start(
        self,
        worker: HouseholdWorker,
        request: HouseholdExecutionRequest,
        *,
        calculation_id: UUID,
        observability_context: dict[str, Any] | None,
    ) -> SimulationStatus:
        """Start the calculation's household function call and record it, or fail it.

        Return the calculation's status: failed when Modal didn't confirm the
        call and the failure was written, pending otherwise.
        """
        try:
            call_id = await asyncio.wait_for(
                self._caller.start_household_run_calculation(
                    worker,
                    request.model_dump(mode="json"),
                    household_run_calculation_id=calculation_id,
                    observability_context=observability_context,
                ),
                timeout=self._call_start_timeout_seconds,
            )
        # Modal raises its own errors; any of them, or the timeout, means the
        # call was not confirmed, and the calculation is failed unless it
        # has started.
        except Exception as error:  # noqa: BLE001  # every unconfirmed call is answered alike
            failed = await self._fail_unconfirmed(error, calculation_id)
            return SimulationStatus.FAILED if failed else SimulationStatus.PENDING
        try:
            status = await asyncio.to_thread(
                self._store.record_calculation_call, calculation_id, call_id
            )
        except SQLAlchemyError as error:
            # The household function claims a pending calculation with no
            # call ID itself, so the calculation goes ahead either way.
            logger.warning(
                "household_run_calculation_call_not_recorded",
                extra=log_extra(
                    error_type=type(error).__name__,
                    **database_row_attributes(
                        "household_run_calculations", calculation_id
                    ),
                ),
            )
            return SimulationStatus.PENDING
        return SimulationStatus.PENDING if status is None else status

    async def _fail_unconfirmed(
        self, error: BaseException, calculation_id: UUID
    ) -> bool:
        """Fail the calculation of a call Modal didn't confirm, unless it started.

        Return whether it was failed. When the write itself fails, the
        calculation is left pending for the stuck-run sweep.
        """
        row = database_row_attributes("household_run_calculations", calculation_id)
        # The log names the error type only; its text could repeat request data.
        logger.error(
            "household_run_calculation_call_unconfirmed",
            extra=log_extra(error_type=type(error).__name__, **row),
        )
        message = (
            "modal_call_refused: Modal did not accept the extra calculation's "
            f"call ({type(error).__name__})."
        )
        try:
            return await asyncio.to_thread(
                self._store.fail_unstarted_calculation, calculation_id, message
            )
        except SQLAlchemyError as write_error:
            logger.warning(
                "household_run_calculation_not_failed",
                extra=log_extra(error_type=type(write_error).__name__, **row),
            )
            return False


def _calculation_request(  # noqa: PLR0913  # the inputs and side, then what is calculated
    inputs: HouseholdReportInputs,
    side: ReportSide,
    *,
    calculation_id: UUID,
    year: int,
    worker: HouseholdWorker,
    variables: tuple[str, ...],
    axes: list[Any] | None,
) -> HouseholdExecutionRequest:
    """Build one side's extra calculation request, refusals at the stored report."""
    with refusals_at_stored_report():
        return household_run_calculation_request(
            side,
            HouseholdReportSideInputs(
                simulation_run_id=calculation_id, reform=inputs.reforms[side]
            ),
            household=inputs.household,
            year=year,
            worker=worker,
            variables=variables,
            axes=axes,
        )


def household_run_calculations_for(
    settings: Settings, database: SimulationDatabaseConnection | None
) -> HouseholdRunCalculationService | None:
    """Build the extra calculation service as the household report one is.

    It needs the simulation database and the v2 Modal environment; without
    them the route answers 503. Nothing is read from Modal until the first
    request.
    """
    if not settings.household_calculations_configured or not isinstance(
        database, SimulationDatabase
    ):
        return None
    return HouseholdRunCalculationService(
        store=HouseholdRunCalculationStore.from_session_factory(
            database.session_factory,
            statement_timeout_milliseconds=STATEMENT_TIMEOUT_MILLISECONDS,
        ),
        workers=ManifestHouseholdWorkers.from_modal(
            manifest_name=settings.v2_manifest_name,
            environment=settings.v2_modal_environment,
        ),
        caller=ModalHouseholdFunctionCaller(settings.v2_modal_environment),
    )
