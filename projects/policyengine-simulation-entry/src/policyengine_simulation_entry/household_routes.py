"""The household calculation routes: submit a calculation, then read its job.

- ``POST /household-calculations`` (permission ``simulation:submit``) creates
  a household job and starts its household function's call, answering 202
  with the job's ID and status. The body either names a stored household
  (``household_id``) or gives one (``household``), with its policy's
  parameter values and year; the second stores no household or policy. A
  202 ``pending`` may also be a job whose call Modal didn't confirm and whose
  state couldn't then be recorded or read: poll the job rather than
  submitting again.
- ``GET /household-calculations/{household_job_id}`` (``simulation:read``)
  returns the job as it stands: its status, the household function's result
  document once it has one, and its error message.

A refused submission answers 400 (a row it names, or the household function it
needs, is missing, or its dynamic has no values this release reads) or 422
(its fields, or the stored data it names, cannot be calculated), naming why.
Either route answers 503 with ``Retry-After`` when household calculations are
not configured or a dependency cannot be read, and a submission does too when
Modal refuses the call and its job was failed; a submission's 503 always means
no job will run. Every 500 of either route is the JSON error with code
``internal_error``: an unexpected failure, a request the service built and the
household contract refuses, or a submission whose job's commit failed after
its row was inserted, so the job may exist.

A submission gets its observability ID from the caller's header, or a new
one, and passes it to the household function. ``household_jobs`` keeps no
observability ID, so a read returns none.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Annotated, Any, Protocol
from uuid import UUID

from fastapi import APIRouter, Body, Depends, Request, status
from fastapi.responses import JSONResponse
from policyengine_simulation_observability.log_records import log_extra

from policyengine_simulation_entry.household_api_models import (
    HouseholdCalculationAccepted,
    HouseholdCalculationBody,
    HouseholdCalculationError,
    HouseholdCalculationState,
    HouseholdRequestUnprocessable,
)
from policyengine_simulation_entry.household_calculations import (
    HouseholdCalculationInternalError,
    HouseholdCalculationOutcomeUnknownError,
    HouseholdCalculationRefusedError,
    HouseholdCalculationUnavailableError,
    HouseholdCalculationUnprocessableError,
)
from policyengine_simulation_entry.household_request_errors import (
    HouseholdCalculationRoute,
)
from policyengine_simulation_entry.requested_versions import (
    REQUESTED_VERSIONS_REFUSED,
    REQUESTED_WORKER,
)
from policyengine_simulation_entry.route_support import (
    log_unexpected_failure,
    observability_context,
)

if TYPE_CHECKING:
    from fastapi import FastAPI
    from policyengine_simulation_persistence import HouseholdJobRecord

    from policyengine_simulation_entry.auth import AuthorizationDependency
    from policyengine_simulation_entry.entry_runtime import EntryRuntime

logger = logging.getLogger(__name__)

SUBMISSION_PATH = "/household-calculations"
JOB_PATH = "/household-calculations/{household_job_id}"
RETRY_AFTER_SECONDS = 10

_ERROR = {"model": HouseholdCalculationError}
_RETRY_AFTER = {
    "Retry-After": {
        "description": "Seconds to wait before asking again",
        "schema": {"type": "integer"},
    }
}
_SUBMISSION_UNPROCESSABLE = {
    "description": (
        "The request's fields, the stored household, policy or dynamic it "
        "names, or the household and policy it gives, cannot be calculated: "
        "one reason per field, its location starting with the request field "
        "it traces to"
    ),
    "model": HouseholdRequestUnprocessable,
}
_SUBMISSION_UNAVAILABLE = {
    "description": (
        "No job will run: household calculations are not configured; the v2 "
        "version manifest or the database cannot be read, and no job was "
        "written; or Modal refused the household function's call, or didn't "
        "accept it in time, and the job named by household_job_id was failed "
        "(modal_call_refused). Retry after Retry-After seconds"
    ),
    "headers": _RETRY_AFTER,
    **_ERROR,
}
_SUBMISSION_INTERNAL_ERROR = {
    "description": (
        "The service failed unexpectedly; built a household function request "
        "the household contract refuses; or may have created the job but "
        "could not confirm its commit, so the job may exist (internal_error)"
    ),
    **_ERROR,
}
_READ_INTERNAL_ERROR = {
    "description": "The service failed unexpectedly (internal_error)",
    **_ERROR,
}
_READ_UNPROCESSABLE = {
    "description": "The household job ID is not a UUID",
    "model": HouseholdRequestUnprocessable,
}
_READ_UNAVAILABLE = {
    "description": (
        "Household calculations are not configured, or the database cannot "
        "be read; retry after Retry-After seconds"
    ),
    "headers": _RETRY_AFTER,
    **_ERROR,
}
_FORBIDDEN = {
    "description": "The caller's token is missing, invalid or lacks the permission"
}


class HouseholdCalculations(Protocol):
    """Submit and read household calculations (``HouseholdCalculationService``)."""

    async def submit(
        self,
        request: HouseholdCalculationBody,
        *,
        observability_context: dict[str, Any] | None,
    ) -> HouseholdCalculationAccepted:
        """Create the household job and start its call; return it as it stands.

        A ``pending`` job may be one whose call Modal didn't confirm.
        """
        ...

    async def read(self, job_id: UUID) -> HouseholdJobRecord | None:
        """Return the household job as it stands, or None."""
        ...


def _error_response(status_code: int, error: HouseholdCalculationError) -> JSONResponse:
    headers = (
        {"Retry-After": str(RETRY_AFTER_SECONDS)}
        if status_code == status.HTTP_503_SERVICE_UNAVAILABLE
        else None
    )
    return JSONResponse(
        error.model_dump(mode="json", exclude_none=True),
        status_code=status_code,
        headers=headers,
    )


def _not_configured() -> JSONResponse:
    return _error_response(
        status.HTTP_503_SERVICE_UNAVAILABLE,
        HouseholdCalculationError(
            code="not_configured",
            detail="Household calculations are not configured.",
        ),
    )


def _unavailable(error: HouseholdCalculationUnavailableError) -> JSONResponse:
    return _error_response(
        status.HTTP_503_SERVICE_UNAVAILABLE,
        HouseholdCalculationError(
            code=error.code,
            detail=error.detail,
            household_job_id=error.household_job_id,
        ),
    )


def _outcome_unknown_response(
    error: HouseholdCalculationOutcomeUnknownError,
) -> JSONResponse:
    """Answer a create whose commit can't be confirmed with the JSON 500.

    The Public API reads a 500 as a job that may exist; a 503 would tell it
    nothing was created. The log is the fixed event
    ``household_job_outcome_unknown`` with the commit error's type, never
    its text, as ``economy_record_outcome_unknown`` logs. It names no job:
    the error carries only that type.
    """
    logger.error(
        "household_job_outcome_unknown",
        extra=log_extra(error_type=error.error_type),
    )
    return _error_response(
        status.HTTP_500_INTERNAL_SERVER_ERROR,
        HouseholdCalculationError(
            code="internal_error",
            detail=(
                "The service may have created the household job, but could not "
                "confirm it was written."
            ),
        ),
    )


_SUBMISSION_FAILURES = (
    HouseholdCalculationRefusedError,
    HouseholdCalculationUnprocessableError,
    HouseholdCalculationInternalError,
    HouseholdCalculationOutcomeUnknownError,
    HouseholdCalculationUnavailableError,
)


def _submission_failure_response(error: Exception) -> JSONResponse:
    """Answer a submission the service refused or could not serve."""
    if isinstance(error, HouseholdCalculationRefusedError):
        return _error_response(
            status.HTTP_400_BAD_REQUEST,
            HouseholdCalculationError(code=error.code, detail=error.detail),
        )
    if isinstance(error, HouseholdCalculationUnprocessableError):
        return JSONResponse(
            {
                "detail": [
                    {"loc": list(reason.loc), "msg": reason.msg, "type": reason.type}
                    for reason in error.reasons
                ]
            },
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        )
    if isinstance(error, HouseholdCalculationUnavailableError):
        return _unavailable(error)
    if isinstance(error, HouseholdCalculationOutcomeUnknownError):
        return _outcome_unknown_response(error)
    # The message names the refused fields the service built, never a value.
    logger.error("household_request_built_wrong: %s", error)
    return _error_response(
        status.HTTP_500_INTERNAL_SERVER_ERROR,
        HouseholdCalculationError(
            code="internal_error",
            detail="The service could not build the household function's request.",
        ),
    )


def _unexpected_failure_response(
    route: str, error: Exception, *, max_characters: int
) -> JSONResponse:
    """Answer an unexpected failure with the JSON 500 the routes declare.

    The log is the fixed event ``household_route_failed``; see
    ``log_unexpected_failure``.
    """
    log_unexpected_failure(
        logger,
        "household_route_failed",
        route=route,
        error=error,
        max_characters=max_characters,
    )
    return _error_response(
        status.HTTP_500_INTERNAL_SERVER_ERROR,
        HouseholdCalculationError(
            code="internal_error", detail="The service could not answer the request."
        ),
    )


def _state(record: HouseholdJobRecord) -> HouseholdCalculationState:
    return HouseholdCalculationState(
        job_id=record.id,
        status=record.status,
        country=record.country,
        household_id=record.household_id,
        policy_id=record.policy_id,
        dynamic_id=record.dynamic_id,
        year=record.year,
        policyengine_version=record.policyengine_version,
        country_package_version=record.country_package_version,
        result=record.result,
        error_message=record.error_message,
        created_at=record.created_at,
        started_at=record.started_at,
        completed_at=record.completed_at,
    )


def add_household_calculation_routes(
    app: FastAPI,
    entry: EntryRuntime,
    calculations: HouseholdCalculations | None,
    *,
    submitter: AuthorizationDependency,
    reader: AuthorizationDependency,
) -> None:
    """Add the household routes; without a service they answer 503."""
    # A refused body is located as a stored household's was.
    router = APIRouter(route_class=HouseholdCalculationRoute)
    log_string_limit = entry.runtime.config.limits.max_string_length

    @router.post(
        SUBMISSION_PATH,
        summary="Submit a household calculation",
        description=(
            "Create a household job calculating a stored household under one "
            "stored policy, or current law, and optionally a stored dynamic, "
            f"for the household's default year, on {REQUESTED_WORKER}, "
            "and start it. Or give the household itself "
            "(household), as API v1's /calculate takes it, with its policy's "
            "parameter values and the year: no household or policy is "
            "stored, and the job names none. Poll the returned id until its "
            "status is succeeded or failed."
        ),
        operation_id="submit_household_calculation",
        status_code=status.HTTP_202_ACCEPTED,
        response_model=HouseholdCalculationAccepted,
        responses={
            202: {
                "description": (
                    "The job was created and its call started; or Modal didn't "
                    "confirm the call and the job's state couldn't be recorded "
                    "or read, and it is answered pending: poll it rather than "
                    "submitting again"
                )
            },
            400: {
                "description": (
                    "A row the request names, or the household function it "
                    "needs, is missing, its dynamic has no parameter values "
                    "this release reads (dynamic_without_values), "
                    f"{REQUESTED_VERSIONS_REFUSED}; code says which"
                ),
                **_ERROR,
            },
            403: _FORBIDDEN,
            422: _SUBMISSION_UNPROCESSABLE,
            500: _SUBMISSION_INTERNAL_ERROR,
            503: _SUBMISSION_UNAVAILABLE,
        },
        dependencies=[Depends(submitter)],
    )
    async def submit_household_calculation(
        body: Annotated[HouseholdCalculationBody, Body()], request: Request
    ) -> JSONResponse:
        if calculations is None:
            return _not_configured()
        observability_id = entry.start_workflow_observability(request)
        try:
            accepted = await calculations.submit(
                body,
                observability_context=observability_context(entry, observability_id),
            )
        except _SUBMISSION_FAILURES as error:
            return _submission_failure_response(error)
        # Every other failure is still answered as the JSON 500 declared.
        except Exception as error:  # noqa: BLE001  # answered as internal_error
            return _unexpected_failure_response(
                SUBMISSION_PATH, error, max_characters=log_string_limit
            )
        return JSONResponse(
            accepted.model_dump(mode="json"), status_code=status.HTTP_202_ACCEPTED
        )

    @router.get(
        JOB_PATH,
        summary="Get a household calculation",
        description=(
            "Return the household job as it stands: its status, the household "
            "function's result document once it has one, and its error message."
        ),
        operation_id="get_household_calculation",
        response_model=HouseholdCalculationState,
        responses={
            200: {"description": "The job as it stands"},
            403: _FORBIDDEN,
            404: {"description": "There is no such household job", **_ERROR},
            422: _READ_UNPROCESSABLE,
            500: _READ_INTERNAL_ERROR,
            503: _READ_UNAVAILABLE,
        },
        dependencies=[Depends(reader)],
    )
    async def get_household_calculation(household_job_id: UUID) -> JSONResponse:
        if calculations is None:
            return _not_configured()
        try:
            record = await calculations.read(household_job_id)
            state = None if record is None else _state(record).model_dump(mode="json")
        except HouseholdCalculationUnavailableError as error:
            return _unavailable(error)
        # Every other failure is still answered as the JSON 500 declared.
        except Exception as error:  # noqa: BLE001  # answered as internal_error
            return _unexpected_failure_response(
                JOB_PATH, error, max_characters=log_string_limit
            )
        if state is None:
            return _error_response(
                status.HTTP_404_NOT_FOUND,
                HouseholdCalculationError(
                    code="unknown_household_job",
                    detail=f"There is no household job {household_job_id}.",
                ),
            )
        return JSONResponse(state)

    app.include_router(router)
