"""Find or create household reports, and start a new run's household function call.

A household report submission names a stored household, the baseline's
stored policy and dynamic and, optionally, the reform's. Identical submissions,
together or apart, end on the same simulations, report and run (C1 · 24's
answer 8). The service:

1. finds the household function for the country of the v2 worker the request
   names by .py version, or of the manifest's default, and its bundle
   (``requested_versions``);
2. reads, in one transaction, the country's catalog version for that
   worker's .py version, its model, the stored household and each side's
   policy and dynamic values, combined as an economy simulation's are, and
   checks each side's household contract request for
   the household's ``default_year`` (on the run IDs it would propose), of
   the variables the request lists, sorted, or of every variable;
3. finds or creates, in one transaction, each side's household simulation
   by its key, the report by its key, which has no options, and its run on
   the worker's versions that hasn't failed and wasn't forced, or else the
   report run naming each side's simulation run on those versions, found
   or inserted, all pending with no Modal call ID, each simulation run it
   inserted recording the listed variables
   (``find_or_create_household_report``);
4. for a report run it created, starts one household function call with
   ``spawn``, passing the report run's ID and both sides' requests, each
   with the side's simulation run as its calculation ID, then records the
   call's ID while the report run is still pending with none (the function
   may have claimed it already). When Modal refuses the call, or does not
   confirm it in time, it fails the report run at once instead, under the
   same condition, and leaves its simulation runs, which may be another
   report run's, to the next call naming them or to the stuck-run sweep; a
   run the function claimed meanwhile, because Modal accepted the call
   after all, is left as it is and answered ``pending``. A run it joined
   gets no call, and is answered with its status as read.

Whatever is missing or cannot be calculated is refused in steps 1 and 2,
before anything is written. The household function then claims the report
run and each simulation run, writes each run's household document, and
finishes the report run; the stuck-run sweep fails a pending run no call
was recorded for. The errors are the economy routes'
(``economy_submission_errors``), so ``POST /reports`` answers both kinds
alike. A stored report's re-run (``household_report_reruns``) takes the same
steps through this service's reads, writes and call.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol
from uuid import UUID, uuid4

from policyengine_simulation_observability.log_records import (
    database_row_attributes,
    log_extra,
)
from policyengine_simulation_persistence import (
    EconomyRecordOutcomeUnknownError,
    EconomyRecordReferenceError,
    HouseholdReportDefinition,
    KeyedHouseholdReport,
    ProposedSide,
    ReportRunStatus,
    ReportSideError,
    RunVersions,
    SharedRowNotSettledError,
    SimulationChoice,
    UnknownCatalogVersionError,
    UnknownHouseholdError,
    recorded_variables,
)
from sqlalchemy.exc import SQLAlchemyError

from policyengine_simulation_entry.economy_submission_errors import (
    REQUEST_BODY,
    EconomySubmissionOutcomeUnknownError,
    EconomySubmissionRefusedError,
    EconomySubmissionUnavailableError,
    EconomySubmissionUnprocessableError,
    UnprocessableReason,
    call_refused,
    reference_refusal,
    simulation_values_refusal,
)
from policyengine_simulation_entry.household_report_api_models import (
    HouseholdReportCreated,
)
from policyengine_simulation_entry.household_report_calculations import (
    HouseholdReportBuildError,
    HouseholdReportSideInputs,
    household_not_calculable,
    household_report_calculation,
    side_runs_calculation,
)
from policyengine_simulation_entry.household_workers import (
    HouseholdFunctionUnavailableError,
    VersionManifestUnavailableError,
)
from policyengine_simulation_entry.requested_versions import (
    RequestedVersionsRefusedError,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from policyengine_simulation_contract.household_report_execution import (
        HouseholdReportRunCalculation,
    )
    from policyengine_simulation_persistence import (
        FoundHouseholdReport,
        HouseholdReportInputs,
        ReportSide,
        StoredHousehold,
    )

    from policyengine_simulation_entry.economy_submission_errors import (
        RecordName,
        RefusalSource,
    )
    from policyengine_simulation_entry.household_report_api_models import (
        HouseholdPolicyChoice,
        HouseholdReportRequest,
    )
    from policyengine_simulation_entry.household_workers import (
        HouseholdReportRunCaller,
        HouseholdWorker,
        HouseholdWorkerSource,
    )
    from policyengine_simulation_entry.requested_versions import RequestedVersions

logger = logging.getLogger(__name__)

# How long a submission waits for Modal to accept the household function's
# call before failing the report run.
CALL_START_TIMEOUT_SECONDS = 10.0


class HouseholdInputReads(Protocol):
    """A household report's input read (``HouseholdReportStore``)."""

    def read_inputs(
        self,
        *,
        country: str,
        household_id: UUID,
        choices: Mapping[ReportSide, SimulationChoice],
        policyengine_version: str,
    ) -> HouseholdReportInputs:
        """Read the catalog version, household and each side's values together."""
        ...


class HouseholdReports(HouseholdInputReads, Protocol):
    """The household report reads and writes (``HouseholdReportStore``)."""

    def find_or_create_report(
        self, report: KeyedHouseholdReport
    ) -> FoundHouseholdReport:
        """Find the report by key, with its run, or create them."""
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
        """Fail the report run, and its simulation runs, while unstarted."""
        ...


@dataclass(frozen=True)
class PreparedHouseholdReport:
    """A household report request read and checked, before any row is written.

    ``report`` is the report it names, with the IDs it proposes; ``worker``
    and ``inputs`` are what its run's call is built from.
    """

    worker: HouseholdWorker
    inputs: HouseholdReportInputs
    report: KeyedHouseholdReport


class HouseholdReportSideRuns(Protocol):
    """A report side's simulation and the simulation run its report run names."""

    @property
    def simulation_id(self) -> UUID:
        """Return the side's simulation."""
        ...

    @property
    def simulation_run_id(self) -> UUID:
        """Return the side's simulation run."""
        ...


def household_report_created(  # noqa: PLR0913  # the report, its run and each side's
    *,
    report_id: UUID,
    run_id: UUID,
    status: ReportRunStatus,
    year: int,
    baseline: HouseholdReportSideRuns,
    reform: HouseholdReportSideRuns | None,
) -> HouseholdReportCreated:
    """Return the 201 answer naming the report, its new run and each side's runs.

    ``reform`` is None for a report of the baseline alone.
    """
    return HouseholdReportCreated(
        report_id=report_id,
        report_run_id=run_id,
        status=status,
        year=year,
        baseline_simulation_id=baseline.simulation_id,
        baseline_simulation_run_id=baseline.simulation_run_id,
        reform_simulation_id=None if reform is None else reform.simulation_id,
        reform_simulation_run_id=None if reform is None else reform.simulation_run_id,
    )


def database_unavailable() -> EconomySubmissionUnavailableError:
    """Return the 503 answering a simulation database that cannot be read."""
    return EconomySubmissionUnavailableError(
        code="database_unavailable", detail="The simulation database could not be read."
    )


def _side_choices(
    request: HouseholdReportRequest,
) -> dict[ReportSide, SimulationChoice]:
    """Return each side the report calculates and its stored policy and dynamic."""
    sides: dict[ReportSide, HouseholdPolicyChoice] = {"baseline": request.baseline}
    if request.reform is not None:
        sides["reform"] = request.reform
    return {
        side: SimulationChoice(policy_id=choice.policy_id, dynamic_id=choice.dynamic_id)
        for side, choice in sides.items()
    }


def _read_refusal(
    error: Exception,
    *,
    country: str,
    policyengine_version: str,
    source: RefusalSource,
) -> EconomySubmissionRefusedError | EconomySubmissionUnprocessableError | None:
    """Return the refusal a store read's error means, or None for another error.

    ``source`` is what names the household, policies and dynamics: the
    request, or the stored report a re-run reads. Every detail is written
    from it, never from the error's text.
    """
    if isinstance(error, UnknownCatalogVersionError):
        return EconomySubmissionRefusedError(
            code="unknown_catalog_version",
            detail=(
                f"{country} has no catalog version for .py "
                f"{policyengine_version}, the v2 worker's version."
            ),
        )
    if isinstance(error, UnknownHouseholdError):
        return EconomySubmissionRefusedError(
            code="unknown_household",
            detail=f"{country} has no stored household {source.named_by} names.",
        )
    if not isinstance(error, ReportSideError):
        return None
    return simulation_values_refusal(
        error.error,
        country=country,
        policyengine_version=policyengine_version,
        named_by=f"{source.named_by}'s {error.side}",
        location=(source.location, error.side),
    )


def listed_variables(variables: Sequence[str] | None) -> tuple[str, ...] | None:
    """Return the variables a request lists as its runs record them: sorted."""
    return None if variables is None else tuple(recorded_variables(variables))


def _report_year(household: StoredHousehold) -> int:
    """Return the year a new report calculates: the household's default year."""
    if household.default_year is None:
        raise household_not_calculable(
            UnprocessableReason(
                loc=("body", "household_id"),
                msg="the household has no default year to calculate",
                type="household_without_default_year",
            )
        )
    return household.default_year


async def requested_report_worker(
    workers: HouseholdWorkerSource, country: str, requested: RequestedVersions
) -> HouseholdWorker:
    """Return the requested worker's household function for the country.

    Raise EconomySubmissionRefusedError when no worker has the requested
    versions, or the one that does has no household function for the country
    (``no_household_function``), and EconomySubmissionUnavailableError when
    the manifest cannot be read.
    """
    try:
        return await asyncio.to_thread(workers.worker, country, requested)
    except RequestedVersionsRefusedError as error:
        raise EconomySubmissionRefusedError(
            code=error.code, detail=str(error)
        ) from None
    except HouseholdFunctionUnavailableError:
        raise EconomySubmissionRefusedError(
            code="no_household_function",
            detail=f"The request's v2 worker has no household function for {country}.",
        ) from None
    except VersionManifestUnavailableError as error:
        logger.warning(
            "household_report_manifest_unavailable",
            extra=log_extra(error_type=type(error.__cause__).__name__),
        )
        raise EconomySubmissionUnavailableError(
            code="manifest_unavailable",
            detail="The v2 version manifest could not be read.",
        ) from None


async def read_report_inputs(  # noqa: PLR0913  # the store, then what the report names
    store: HouseholdInputReads,
    *,
    country: str,
    household_id: UUID,
    choices: Mapping[ReportSide, SimulationChoice],
    worker: HouseholdWorker,
    source: RefusalSource = REQUEST_BODY,
) -> HouseholdReportInputs:
    """Read a household report's inputs; answer each refusal as ``source``'s error.

    See ``HouseholdReportStore.read_inputs``; the catalog version is the one
    for ``worker``'s .py version. A database that cannot be read answers
    EconomySubmissionUnavailableError (``database_unavailable``).
    """
    policyengine_version = worker.bundle.policyengine_version
    try:
        return await asyncio.to_thread(
            lambda: store.read_inputs(
                country=country,
                household_id=household_id,
                choices=choices,
                policyengine_version=policyengine_version,
            )
        )
    except SQLAlchemyError as error:
        logger.warning(
            "household_report_inputs_unreadable",
            extra=log_extra(error_type=type(error).__name__),
        )
        raise database_unavailable() from None
    except Exception as error:
        refusal = _read_refusal(
            error,
            country=country,
            policyengine_version=policyengine_version,
            source=source,
        )
        if refusal is None:
            raise
        raise refusal from None


class HouseholdReportSubmissionService[Store: HouseholdReports = HouseholdReports]:
    """Create household reports and start the household function call for each.

    The database and the manifest are read on threads, so the event loop
    never waits on them. ``Store`` is the store's type: a subclass that
    writes more of the database names a protocol with more methods.
    """

    def __init__(
        self,
        *,
        store: Store,
        workers: HouseholdWorkerSource,
        caller: HouseholdReportRunCaller,
        call_start_timeout_seconds: float = CALL_START_TIMEOUT_SECONDS,
        new_id: Callable[[], UUID] = uuid4,
    ) -> None:
        """Use these seams; tests replace each of them."""
        self._store = store
        self._workers = workers
        self._caller = caller
        self._call_start_timeout_seconds = call_start_timeout_seconds
        self._new_id = new_id

    async def submit_report(
        self,
        request: HouseholdReportRequest,
        *,
        observability_context: dict[str, Any] | None,
    ) -> HouseholdReportCreated:
        """Find or create the report and its run, and start a run it created.

        A run the request joined, pending, running or succeeded, gets no
        call and is answered as it is. Raise EconomySubmissionRefusedError
        (400) or EconomySubmissionUnprocessableError (422) before writing
        anything; EconomySubmissionUnavailableError (503) when the manifest
        or the database cannot be read, or, naming the report, when Modal
        doesn't confirm the call and the report run was failed;
        EconomySubmissionOutcomeUnknownError (500) when the create's commit
        failed after its rows were inserted; and HouseholdReportBuildError
        (500) when the service built a request the contract refuses.
        """
        prepared = await self._prepare_report(request)
        worker, inputs, report = prepared.worker, prepared.inputs, prepared.report
        year = report.definition.year
        found = await self._create(lambda: self._store.find_or_create_report(report))
        status = found.run.status
        if found.run.inserted:
            run_ids: dict[ReportSide, UUID] = {
                "baseline": found.baseline.simulation_run_id
            }
            if found.reform is not None:
                run_ids["reform"] = found.reform.simulation_run_id
            status = await self._start_report_run(
                worker,
                side_runs_calculation(
                    inputs,
                    year=year,
                    run_ids=run_ids,
                    worker=worker,
                    variables=report.variables,
                ),
                report_id=found.report_id,
                run_id=found.run.id,
                # Its simulation runs may be another report run's.
                simulation_run_ids=(),
                observability_context=observability_context,
            )
        return household_report_created(
            report_id=found.report_id,
            run_id=found.run.id,
            status=status,
            year=year,
            baseline=found.baseline,
            reform=found.reform,
        )

    async def _prepare_report(
        self, request: HouseholdReportRequest
    ) -> PreparedHouseholdReport:
        """Read and check what the report request names, writing nothing.

        Steps 1 and 2 (the module's): return the report the request names,
        keyed, with the IDs it proposes, and what its run is calculated
        from. Each side's household contract request is checked on the run
        IDs it proposes. Raise as ``submit_report`` does before writing
        anything.
        """
        worker = await self._worker(request.country, request.requested_versions)
        inputs = await self._read_inputs(
            country=request.country,
            household_id=request.household_id,
            choices=_side_choices(request),
            worker=worker,
        )
        report = self._keyed_report(request, worker, inputs)
        side_runs_calculation(
            inputs,
            year=report.definition.year,
            run_ids={
                side: proposed.simulation_run_id
                for side, proposed in report.proposed_sides.items()
            },
            worker=worker,
            variables=report.variables,
        )
        return PreparedHouseholdReport(worker=worker, inputs=inputs, report=report)

    async def _worker(
        self, country: str, requested: RequestedVersions
    ) -> HouseholdWorker:
        return await requested_report_worker(self._workers, country, requested)

    async def _read_inputs(
        self,
        *,
        country: str,
        household_id: UUID,
        choices: Mapping[ReportSide, SimulationChoice],
        worker: HouseholdWorker,
        source: RefusalSource = REQUEST_BODY,
    ) -> HouseholdReportInputs:
        """Read the report's inputs; answer each refusal as ``source``'s error."""
        return await read_report_inputs(
            self._store,
            country=country,
            household_id=household_id,
            choices=choices,
            worker=worker,
            source=source,
        )

    def _keyed_report(
        self,
        request: HouseholdReportRequest,
        worker: HouseholdWorker,
        inputs: HouseholdReportInputs,
    ) -> KeyedHouseholdReport:
        """Return the report the request names, with the IDs it proposes.

        The report calculates the household's default year, and has no
        options (``reports.inputs`` is empty). Each side's key names its
        policy and dynamic. Its runs calculate the listed variables, sorted.
        """
        report_id, run_id = self._new_id(), self._new_id()
        choices = _side_choices(request)
        proposed = {
            side: ProposedSide(
                simulation_id=self._new_id(), simulation_run_id=self._new_id()
            )
            for side in choices
        }
        return KeyedHouseholdReport(
            definition=HouseholdReportDefinition(
                country=request.country,
                baseline=choices["baseline"],
                reform=choices.get("reform"),
                household_id=request.household_id,
                year=_report_year(inputs.household),
            ),
            report_id=report_id,
            run_id=run_id,
            baseline=proposed["baseline"],
            reform=proposed.get("reform"),
            tax_benefit_model_id=inputs.tax_benefit_model_id,
            tax_benefit_model_version_id=inputs.catalog_version_id,
            versions=RunVersions(
                country_package_version=worker.bundle.country_package_version,
                policyengine_version=worker.bundle.policyengine_version,
            ),
            variables=listed_variables(request.variables),
        )

    async def _create[Created](
        self,
        create: Callable[[], Created],
        *,
        rerun: bool = False,
        source: RefusalSource = REQUEST_BODY,
    ) -> Created:
        """Create the rows; answer a refusal, an unknown outcome or an outage.

        Return what ``create`` returns. A commit that failed after the rows
        were inserted may have written them, so it is never answered as
        unavailable, which would tell the caller nothing was created.
        ``rerun`` says the rows are a stored report's new run, and
        ``source`` what names a refused row.
        """
        try:
            return await asyncio.to_thread(create)
        except EconomyRecordReferenceError as error:
            raise reference_refusal(error, source) from None
        except EconomyRecordOutcomeUnknownError as error:
            # The route logs it, with the commit error's type.
            record: RecordName = "report"
            raise EconomySubmissionOutcomeUnknownError(
                record, error_type=type(error.__cause__).__name__, rerun=rerun
            ) from None
        # A run kept failing between a lookup's insert and its read; its
        # transaction wrote nothing, so the caller may ask again.
        except (SharedRowNotSettledError, SQLAlchemyError) as error:
            logger.warning(
                "household_report_not_created",
                extra=log_extra(error_type=type(error).__name__),
            )
            raise database_unavailable() from None

    async def _start_report_run(  # noqa: PLR0913  # the call, then the runs it calculates
        self,
        worker: HouseholdWorker,
        calculation: HouseholdReportRunCalculation,
        *,
        report_id: UUID,
        run_id: UUID,
        simulation_run_ids: Sequence[UUID],
        observability_context: dict[str, Any] | None,
        rerun: bool = False,
    ) -> ReportRunStatus:
        """Start the report run's household function call and record it, or fail it.

        ``simulation_run_ids`` are the simulation runs that fail with the
        report run: a forced re-run's, which only it names, and none for a
        run whose simulation runs may be another report run's; ``rerun``
        says the report existed before its new run.
        """
        try:
            call_id = await asyncio.wait_for(
                self._caller.start_report_run(
                    worker,
                    calculation.model_dump(mode="json"),
                    report_run_id=run_id,
                    observability_context=observability_context,
                ),
                timeout=self._call_start_timeout_seconds,
            )
        # Modal raises its own errors; any of them, or the timeout, means the
        # call was not confirmed, and the run is failed unless it has started.
        except Exception as error:  # noqa: BLE001  # every unconfirmed call is answered alike
            failed = await self._fail_unconfirmed(
                error,
                report_id=report_id,
                run_id=run_id,
                simulation_run_ids=simulation_run_ids,
            )
            if failed:
                refused = call_refused(
                    "report", report_id, rerun_id=run_id if rerun else None
                )
                raise refused from None
            return ReportRunStatus.PENDING
        try:
            status = await asyncio.to_thread(
                self._store.record_report_call, run_id, call_id
            )
        except SQLAlchemyError as error:
            # The household function claims a pending run with no call ID
            # itself, so the calculation goes ahead either way.
            logger.warning(
                "household_report_call_not_recorded",
                extra=log_extra(
                    error_type=type(error).__name__,
                    **database_row_attributes("reports", report_id),
                ),
            )
            return ReportRunStatus.PENDING
        return ReportRunStatus.PENDING if status is None else status

    async def _fail_unconfirmed(
        self,
        error: BaseException,
        *,
        report_id: UUID,
        run_id: UUID,
        simulation_run_ids: Sequence[UUID],
    ) -> bool:
        """Fail the report run of a call Modal didn't confirm, unless it started.

        Return whether it was failed. Modal may have accepted the call after
        the wait ended, and its function claimed the run first: the failure
        write then changes nothing. When the write itself fails, the run is
        left pending: the report exists, so it is answered as created, and
        the stuck-run sweep fails the run if no call ever claims it.
        """
        # The log names the error type only; its text could repeat request data.
        logger.error(
            "household_report_call_unconfirmed",
            extra=log_extra(
                error_type=type(error).__name__,
                **database_row_attributes("reports", report_id),
            ),
        )
        message = (
            "modal_call_refused: Modal did not accept the report's call "
            f"({type(error).__name__})."
        )
        try:
            return await asyncio.to_thread(
                self._store.fail_unstarted_report,
                run_id,
                simulation_run_ids,
                message,
            )
        except SQLAlchemyError as write_error:
            logger.warning(
                "household_report_run_not_failed",
                extra=log_extra(
                    error_type=type(write_error).__name__,
                    **database_row_attributes("reports", report_id),
                ),
            )
            return False


# The calculation building moved to household_report_calculations; its names
# stay importable here.
__all__ = [
    "CALL_START_TIMEOUT_SECONDS",
    "HouseholdInputReads",
    "HouseholdReportBuildError",
    "HouseholdReportSideInputs",
    "HouseholdReportSideRuns",
    "HouseholdReportSubmissionService",
    "HouseholdReports",
    "database_unavailable",
    "household_report_calculation",
    "household_report_created",
    "listed_variables",
    "read_report_inputs",
    "requested_report_worker",
    "side_runs_calculation",
]
