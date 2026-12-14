"""Submit a household calculation as a household job, and read the job back.

A submission names a stored household, and optionally a stored policy and
a stored dynamic, or gives a household and its policy's parameter values
itself. The service:

1. finds the household function for the country of the v2 worker the request
   names by .py version, or of the manifest's default, and its bundle
   (``requested_versions``);
2. for a stored household, reads, in one transaction, the country's catalog
   version for that worker's .py version, the stored household, and the
   policy's and the dynamic's values together, as an economy simulation
   reads them, and builds the household contract's request for the
   household's ``default_year``; for a household given in the request, reads
   the catalog version alone and builds the request from the situation, for
   the request's ``year`` (``household_job_preparation``). Either has the new
   job's ID as its calculation ID;
3. creates the job ``pending`` with no Modal call ID; the job of a household
   given in the request names no household, policy or dynamic, and nothing
   else is written for it. When the commit fails
   after the job's row was inserted, PostgreSQL may have applied it: the job
   may exist, so no call is started and the submission is answered as one
   that may have created it;
4. starts the household function's call with ``spawn``, passing the job's
   ID, then records the call's ID while the job is still pending with none
   (the function may have claimed it already). When Modal refuses the call,
   or does not confirm it in time, it fails the job at once instead, under
   the same condition; a job the function claimed meanwhile, because Modal
   accepted the call after all, is answered as it stands.

Whatever is missing or cannot be calculated is refused in steps 1 and 2,
before anything is written. The household function then claims the job and
records its result or failure; the stuck-run sweep fails a pending job no
call was recorded for.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any, Protocol
from uuid import UUID, uuid4

from policyengine_simulation_observability.log_records import (
    database_row_attributes,
    log_extra,
)
from policyengine_simulation_persistence import (
    DynamicWithoutValuesError,
    EconomyRecordOutcomeUnknownError,
    HouseholdJobReferenceError,
    HouseholdJobStatus,
    MissingPolicyParametersError,
    OverlappingReformError,
    UnknownCatalogVersionError,
    UnknownDynamicError,
    UnknownHouseholdError,
    UnknownPolicyError,
)
from sqlalchemy.exc import SQLAlchemyError

from policyengine_simulation_entry.household_api_models import (
    HouseholdCalculationAccepted,
    InlineHouseholdCalculationRequest,
)
from policyengine_simulation_entry.household_job_preparation import (
    HouseholdCalculationInternalError,
    HouseholdCalculationUnprocessableError,
    PreparedHouseholdJob,
    UnprocessableReason,
    prepare_household_job,
    prepare_inline_household_job,
    refuse_axes_given_twice,
)
from policyengine_simulation_entry.household_workers import (
    HouseholdFunctionUnavailableError,
    VersionManifestUnavailableError,
)
from policyengine_simulation_entry.requested_versions import (
    RequestedVersionsRefusedError,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from policyengine_simulation_persistence import (
        HouseholdCalculationInputs,
        HouseholdJobRecord,
        NewHouseholdJob,
    )

    from policyengine_simulation_entry.household_api_models import (
        HouseholdCalculationBody,
        HouseholdCalculationRequest,
        HouseholdRefusalCode,
        HouseholdUnavailableCode,
    )
    from policyengine_simulation_entry.household_workers import (
        HouseholdFunctionCaller,
        HouseholdWorker,
        HouseholdWorkerSource,
    )
    from policyengine_simulation_entry.requested_versions import RequestedVersions

# The moved preparation's names, which callers still import from here.
__all__ = [
    "HouseholdCalculationInternalError",
    "HouseholdCalculationOutcomeUnknownError",
    "HouseholdCalculationRefusedError",
    "HouseholdCalculationService",
    "HouseholdCalculationUnavailableError",
    "HouseholdCalculationUnprocessableError",
    "HouseholdJobs",
    "PreparedHouseholdJob",
    "UnprocessableReason",
    "prepare_household_job",
]

logger = logging.getLogger(__name__)

# How long a submission waits for Modal to accept the household function's
# call before failing the job.
CALL_START_TIMEOUT_SECONDS = 10.0
# The job's columns whose foreign keys can refuse it, and the row each names.
_REFERENCED_ROWS = {
    "household_id": "household",
    "policy_id": "policy",
    "dynamic_id": "dynamic",
    "tax_benefit_model_version_id": "catalog version",
}


class HouseholdCalculationRefusedError(Exception):
    """A row the submission names or the function it needs is missing, or its values.

    ``dynamic_without_values``: the dynamic exists, but this release reads
    none of its parameter values.
    """

    def __init__(self, *, code: HouseholdRefusalCode, detail: str) -> None:
        """Keep the reason's code and its description."""
        super().__init__(detail)
        self.code: HouseholdRefusalCode = code
        self.detail = detail


class HouseholdCalculationOutcomeUnknownError(Exception):
    """The job may have been created, but that can't be confirmed.

    The commit failed after the job's row was inserted, and no call was
    started. The route answers 500, which the Public API reads as a job that
    may exist, never a 503, which it reads as nothing created.
    ``error_type`` is the commit error's type.
    """

    def __init__(self, *, error_type: str) -> None:
        """Keep the commit error's type."""
        super().__init__("the household job may have been created")
        self.error_type = error_type


class HouseholdCalculationUnavailableError(Exception):
    """A dependency could not be read or refused the call; ask again later.

    ``household_job_id`` names the job that was failed, when one was created.
    """

    def __init__(
        self,
        *,
        code: HouseholdUnavailableCode,
        detail: str,
        household_job_id: UUID | None = None,
    ) -> None:
        """Keep the reason's code, its description and any failed job."""
        super().__init__(detail)
        self.code: HouseholdUnavailableCode = code
        self.detail = detail
        self.household_job_id = household_job_id


class HouseholdJobs(Protocol):
    """The household job reads and writes (``HouseholdJobStore``)."""

    def read_inputs(
        self,
        *,
        country: str,
        household_id: UUID,
        policy_id: UUID | None,
        dynamic_id: UUID | None,
        policyengine_version: str,
    ) -> HouseholdCalculationInputs:
        """Read the catalog version, household, policy and dynamic together."""
        ...

    def read_catalog_version(self, *, country: str, policyengine_version: str) -> UUID:
        """Read the country's catalog version alone, for a household in the request."""
        ...

    def create_job(self, job: NewHouseholdJob) -> None:
        """Create the job pending with no call."""
        ...

    def record_call(
        self, job_id: UUID, modal_call_id: str
    ) -> HouseholdJobStatus | None:
        """Record the call ID while the job is pending with none."""
        ...

    def fail_unstarted(self, job_id: UUID, error_message: str) -> bool:
        """Fail the job while it is pending with no call ID."""
        ...

    def read(self, job_id: UUID) -> HouseholdJobRecord | None:
        """Return the job as it stands."""
        ...


def _database_unavailable() -> HouseholdCalculationUnavailableError:
    return HouseholdCalculationUnavailableError(
        code="database_unavailable", detail="The simulation database could not be read."
    )


class HouseholdCalculationService:
    """Submit household calculations as household jobs, and read the jobs back.

    The database and the manifest are read on threads, so the event loop
    never waits on them.
    """

    def __init__(
        self,
        *,
        store: HouseholdJobs,
        workers: HouseholdWorkerSource,
        caller: HouseholdFunctionCaller,
        call_start_timeout_seconds: float = CALL_START_TIMEOUT_SECONDS,
        new_job_id: Callable[[], UUID] = uuid4,
    ) -> None:
        """Use these seams; tests replace each of them."""
        self._store = store
        self._workers = workers
        self._caller = caller
        self._call_start_timeout_seconds = call_start_timeout_seconds
        self._new_job_id = new_job_id

    async def submit(
        self,
        request: HouseholdCalculationBody,
        *,
        observability_context: dict[str, Any] | None,
    ) -> HouseholdCalculationAccepted:
        """Create the household job and start its call; return it as it stands.

        Raise HouseholdCalculationRefusedError (400) or
        HouseholdCalculationUnprocessableError (422) before writing anything,
        HouseholdCalculationInternalError (500) when the service builds a
        request the contract refuses, HouseholdCalculationOutcomeUnknownError
        (500) when the job's commit failed after its row was inserted, and
        HouseholdCalculationUnavailableError (503) when the manifest or
        database cannot be read and no job was written, or Modal doesn't
        confirm the call and the job was failed.
        """
        worker = await self._worker(request.country, request.requested_versions)
        prepared = (
            await self._prepare_inline(request, worker)
            if isinstance(request, InlineHouseholdCalculationRequest)
            else await self._prepare(request, worker)
        )
        await self._create(prepared.job)
        job_id = prepared.job.id
        try:
            call_id = await asyncio.wait_for(
                self._caller.spawn(
                    worker,
                    prepared.payload,
                    household_job_id=job_id,
                    observability_context=observability_context,
                ),
                timeout=self._call_start_timeout_seconds,
            )
        # Modal raises its own errors; any of them, or the timeout, means the
        # call was not confirmed, and the job is failed unless it has started.
        except Exception as error:  # noqa: BLE001  # every unconfirmed call is answered alike
            return await self._answer_unconfirmed_call(job_id, error)
        status = await self._record_call(job_id, call_id)
        return HouseholdCalculationAccepted(job_id=job_id, status=status)

    async def read(self, job_id: UUID) -> HouseholdJobRecord | None:
        """Return the household job as it stands, or None when there is none.

        Raise HouseholdCalculationUnavailableError when it cannot be read.
        """
        try:
            return await asyncio.to_thread(self._store.read, job_id)
        except SQLAlchemyError as error:
            logger.warning(
                "household_job_read_failed",
                extra=log_extra(error_type=type(error).__name__),
            )
            raise _database_unavailable() from None

    async def _worker(
        self, country: str, requested: RequestedVersions
    ) -> HouseholdWorker:
        try:
            return await asyncio.to_thread(self._workers.worker, country, requested)
        except RequestedVersionsRefusedError as error:
            raise HouseholdCalculationRefusedError(
                code=error.code, detail=str(error)
            ) from None
        except HouseholdFunctionUnavailableError as error:
            raise HouseholdCalculationRefusedError(
                code="no_household_function", detail=str(error)
            ) from None
        except VersionManifestUnavailableError as error:
            logger.warning(
                "household_manifest_unavailable",
                extra=log_extra(error_type=type(error.__cause__).__name__),
            )
            raise HouseholdCalculationUnavailableError(
                code="manifest_unavailable",
                detail="The v2 version manifest could not be read.",
            ) from None

    async def _prepare(
        self, request: HouseholdCalculationRequest, worker: HouseholdWorker
    ) -> PreparedHouseholdJob:
        policyengine_version = worker.bundle.policyengine_version
        try:
            inputs = await asyncio.to_thread(
                self._store.read_inputs,
                country=request.country,
                household_id=request.household_id,
                policy_id=request.policy_id,
                dynamic_id=request.dynamic_id,
                policyengine_version=policyengine_version,
            )
        except UnknownCatalogVersionError as error:
            raise HouseholdCalculationRefusedError(
                code="unknown_catalog_version",
                detail=f"{error}, the v2 worker's version",
            ) from None
        except UnknownHouseholdError as error:
            raise HouseholdCalculationRefusedError(
                code="unknown_household", detail=str(error)
            ) from None
        except UnknownPolicyError as error:
            raise HouseholdCalculationRefusedError(
                code="unknown_policy", detail=str(error)
            ) from None
        except UnknownDynamicError as error:
            raise HouseholdCalculationRefusedError(
                code="unknown_dynamic", detail=str(error)
            ) from None
        except DynamicWithoutValuesError as error:
            raise HouseholdCalculationRefusedError(
                code="dynamic_without_values", detail=str(error)
            ) from None
        except MissingPolicyParametersError as error:
            field_name = "policy_id" if error.source == "policy" else "dynamic_id"
            raise HouseholdCalculationUnprocessableError(
                tuple(
                    UnprocessableReason(
                        loc=("body", field_name, name),
                        msg=(
                            f"the catalog version for .py {policyengine_version} "
                            "has no such parameter"
                        ),
                        type="missing_parameter",
                    )
                    for name in error.parameter_names
                )
            ) from None
        except OverlappingReformError as error:
            raise HouseholdCalculationUnprocessableError(
                tuple(
                    UnprocessableReason(
                        loc=("body", "dynamic_id", name),
                        msg="the policy and the dynamic both set this parameter",
                        type="overlapping_parameter",
                    )
                    for name in error.parameter_names
                )
            ) from None
        except SQLAlchemyError as error:
            logger.warning(
                "household_inputs_unreadable",
                extra=log_extra(error_type=type(error).__name__),
            )
            raise _database_unavailable() from None
        return prepare_household_job(request, worker, inputs, job_id=self._new_job_id())

    async def _prepare_inline(
        self, request: InlineHouseholdCalculationRequest, worker: HouseholdWorker
    ) -> PreparedHouseholdJob:
        """Read the catalog version alone, then build the job from the request.

        The request's axes are checked first, so a refused body reads nothing.
        """
        refuse_axes_given_twice(request)
        policyengine_version = worker.bundle.policyengine_version
        try:
            catalog_version_id = await asyncio.to_thread(
                self._store.read_catalog_version,
                country=request.country,
                policyengine_version=policyengine_version,
            )
        except UnknownCatalogVersionError as error:
            raise HouseholdCalculationRefusedError(
                code="unknown_catalog_version",
                detail=f"{error}, the v2 worker's version",
            ) from None
        except SQLAlchemyError as error:
            logger.warning(
                "household_inputs_unreadable",
                extra=log_extra(error_type=type(error).__name__),
            )
            raise _database_unavailable() from None
        return prepare_inline_household_job(
            request,
            worker,
            catalog_version_id=catalog_version_id,
            job_id=self._new_job_id(),
        )

    async def _create(self, job: NewHouseholdJob) -> None:
        try:
            await asyncio.to_thread(self._store.create_job, job)
        except HouseholdJobReferenceError as error:
            referenced = {
                "household_id": job.household_id,
                "policy_id": job.policy_id,
                "dynamic_id": job.dynamic_id,
                "tax_benefit_model_version_id": job.tax_benefit_model_version_id,
            }
            column = error.column_name
            detail = (
                f"the {_REFERENCED_ROWS[column]} {referenced[column]} no longer exists"
                if column in _REFERENCED_ROWS
                else "a row the household job names no longer exists"
            )
            raise HouseholdCalculationRefusedError(
                code="missing_reference", detail=detail
            ) from None
        except EconomyRecordOutcomeUnknownError as error:
            # The route logs it, with the commit error's type.
            raise HouseholdCalculationOutcomeUnknownError(
                error_type=type(error.__cause__).__name__
            ) from None
        except SQLAlchemyError as error:
            logger.warning(
                "household_job_not_created",
                extra=log_extra(error_type=type(error).__name__),
            )
            raise _database_unavailable() from None

    async def _answer_unconfirmed_call(
        self, job_id: UUID, error: BaseException
    ) -> HouseholdCalculationAccepted:
        """Fail the job of a call Modal didn't confirm, unless it has started.

        Modal may have accepted the call after the wait ended, and its
        household function claimed the job first: the failure write then
        changes nothing, and the job is answered as it stands. Raise
        HouseholdCalculationUnavailableError ``modal_call_refused`` when the
        job was failed. When the failure write, or reading the job back,
        itself fails, the job is answered pending: it exists, so the caller
        reads it rather than submitting again, and the stuck-run sweep fails
        it if no call ever starts.
        """
        # The log names the error type only; its text could repeat request data.
        logger.error(
            "household_call_unconfirmed",
            extra=log_extra(
                error_type=type(error).__name__,
                **database_row_attributes("household_jobs", job_id),
            ),
        )
        message = (
            "Modal did not accept the household function's call "
            f"({type(error).__name__})."
        )
        try:
            failed = await asyncio.to_thread(
                self._store.fail_unstarted, job_id, message
            )
        except SQLAlchemyError as write_error:
            # The stuck-run sweep fails the job later if it stays pending.
            logger.warning(
                "household_job_not_failed",
                extra=log_extra(
                    error_type=type(write_error).__name__,
                    **database_row_attributes("household_jobs", job_id),
                ),
            )
            return HouseholdCalculationAccepted(
                job_id=job_id, status=HouseholdJobStatus.PENDING
            )
        if failed:
            raise HouseholdCalculationUnavailableError(
                code="modal_call_refused",
                detail=(
                    "Modal did not accept the household function's call; the job "
                    "was failed."
                ),
                household_job_id=job_id,
            )
        try:
            record = await asyncio.to_thread(self._store.read, job_id)
        except SQLAlchemyError as read_error:
            logger.warning(
                "household_job_not_read",
                extra=log_extra(
                    error_type=type(read_error).__name__,
                    **database_row_attributes("household_jobs", job_id),
                ),
            )
        else:
            if record is not None:
                return HouseholdCalculationAccepted(job_id=job_id, status=record.status)
        return HouseholdCalculationAccepted(
            job_id=job_id, status=HouseholdJobStatus.PENDING
        )

    async def _record_call(self, job_id: UUID, call_id: str) -> HouseholdJobStatus:
        """Record the call's ID; when that fails, answer the job as created.

        The household function claims a pending job with no call ID itself,
        so the calculation goes ahead either way.
        """
        try:
            status = await asyncio.to_thread(self._store.record_call, job_id, call_id)
        except SQLAlchemyError as error:
            logger.warning(
                "household_call_not_recorded",
                extra=log_extra(
                    error_type=type(error).__name__,
                    **database_row_attributes("household_jobs", job_id),
                ),
            )
            return HouseholdJobStatus.PENDING
        return HouseholdJobStatus.PENDING if status is None else status
