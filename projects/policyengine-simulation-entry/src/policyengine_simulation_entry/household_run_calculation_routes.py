"""The route that finds or starts a household report run's extra calculations.

``POST /reports/{report_id}/runs/{report_run_id}/household-calculations``
(permission ``simulation:submit``) calculates the listed variables of each
side's simulation run of a household report run, or its household across
the given axes, under the run's household, policy, dynamic, year and
versions. For each distinct simulation run it finds the extra calculation of
the same variables and axes that hasn't failed, or creates one and starts
its household function call, answering 201 with each side's calculation and
its status; API v1 reads the calculated household from the calculation's
row. A calculation Modal refused is answered failed, and the next identical
request starts another.

It answers 404 for an unknown report or run, 409 for a run that failed or
one on other versions than the worker's (``requested_versions``), and 422
for a report that is not a household report or a calculation the household
contract refuses; then nothing is written. The other answers are a household
report re-run's: 400 when a row the stored report names is missing or no
worker has the versions the request names, 503 with ``Retry-After`` before any
write, and the JSON 500, which says when the calculations may have been
written.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, Protocol
from uuid import UUID

from fastapi import APIRouter, Depends, Request, status
from fastapi.responses import JSONResponse
from policyengine_simulation_observability.log_records import log_extra

from policyengine_simulation_entry.economy_api_models import (
    EconomyError,
    EconomyRequestUnprocessable,
)
from policyengine_simulation_entry.economy_routes import (
    ERROR_ANSWER,
    FORBIDDEN_ANSWER,
    RETRY_AFTER_HEADER,
    SUBMISSION_FAILURES,
    error_response,
    not_configured_response,
    submission_failure_response,
    unexpected_failure_response,
    unknown_record_response,
)
from policyengine_simulation_entry.economy_submission_errors import (
    EconomyRecordNotFoundError,
    EconomyRerunConflictError,
)
from policyengine_simulation_entry.household_run_calculation_api_models import (
    HouseholdRunCalculationRequest,
    HouseholdRunCalculationsCreated,
)
from policyengine_simulation_entry.household_run_calculations import (
    HouseholdRunCalculationsOutcomeUnknownError,
    ReportRunNotFoundError,
)
from policyengine_simulation_entry.requested_versions import (
    REQUESTED_VERSIONS_REFUSED,
)
from policyengine_simulation_entry.route_support import observability_context

if TYPE_CHECKING:
    from fastapi import FastAPI

    from policyengine_simulation_entry.auth import AuthorizationDependency
    from policyengine_simulation_entry.entry_runtime import EntryRuntime

logger = logging.getLogger(__name__)

HOUSEHOLD_RUN_CALCULATIONS_PATH = (
    "/reports/{report_id}/runs/{report_run_id}/household-calculations"
)


class HouseholdRunCalculationCreates(Protocol):
    """Find or start extra calculations (``HouseholdRunCalculationService``)."""

    async def create_calculations(
        self,
        report_id: UUID,
        report_run_id: UUID,
        request: HouseholdRunCalculationRequest,
        *,
        observability_context: dict[str, Any] | None,
    ) -> HouseholdRunCalculationsCreated:
        """Find or start each side's extra calculation of the report run."""
        ...


_RESPONSES: dict[int | str, dict[str, Any]] = {
    201: {
        "description": (
            "Each side's extra calculation: one found that hasn't failed, "
            "pending, running or succeeded, which gets no new call, or one "
            "created and started, or failed at once when Modal refused its call"
        )
    },
    400: {
        "description": (
            "A row the stored report names, such as its household, policy or "
            "dynamic, or the worker's household function or catalog "
            f"version, is missing, {REQUESTED_VERSIONS_REFUSED}; nothing was "
            "written"
        ),
        **ERROR_ANSWER,
    },
    403: FORBIDDEN_ANSWER,
    404: {
        "description": (
            "There is no such report (code unknown_report), or the report has "
            "no run of that ID (code unknown_report_run)"
        ),
        **ERROR_ANSWER,
    },
    409: {
        "description": (
            "The run failed (report_run_failed), or calculated on other "
            "versions than the worker's (report_run_not_current): "
            "re-run the report first; or the stored report lacks a row its "
            "runs calculate on (rerun_not_supported). Nothing was written"
        ),
        **ERROR_ANSWER,
    },
    422: {
        "description": (
            "The IDs or the body are malformed; or the report is not a "
            "household report (household_calculations_not_available, located "
            "at the path's report_id); or the stored household or policies "
            "cannot be calculated (household_not_calculable, "
            "missing_parameters or overlapping_parameters, located under "
            "report). Nothing was written"
        ),
        "model": EconomyRequestUnprocessable,
    },
    500: {
        "description": (
            "The service failed unexpectedly, or could not confirm the "
            "calculations were written (internal_error), possibly after "
            "creating them; an identical request finds them"
        ),
        **ERROR_ANSWER,
    },
    503: {
        "description": (
            "Household reports are not configured, or the v2 version manifest "
            "or the database cannot be read; nothing was written. Retry after "
            "Retry-After seconds"
        ),
        "headers": RETRY_AFTER_HEADER,
        **ERROR_ANSWER,
    },
}


def _failure_response(
    error: Exception, report_id: UUID, report_run_id: UUID
) -> JSONResponse:
    """Answer a request the service refused or could not serve."""
    if isinstance(error, EconomyRecordNotFoundError):
        return unknown_record_response("report", report_id)
    if isinstance(error, ReportRunNotFoundError):
        return error_response(
            status.HTTP_404_NOT_FOUND,
            EconomyError(
                code="unknown_report_run",
                detail=f"Report {report_id} has no run {report_run_id}.",
            ),
        )
    if isinstance(error, EconomyRerunConflictError):
        return error_response(
            status.HTTP_409_CONFLICT,
            EconomyError(code=error.code, detail=error.detail),
        )
    if isinstance(error, HouseholdRunCalculationsOutcomeUnknownError):
        return _outcome_unknown_response(error)
    return submission_failure_response(error, "report")


def _outcome_unknown_response(
    error: HouseholdRunCalculationsOutcomeUnknownError,
) -> JSONResponse:
    """Answer calculations whose commit can't be confirmed with the JSON 500.

    The log is the fixed event ``household_run_calculations_outcome_unknown``
    with the commit error's type, never its text, as
    ``economy_record_outcome_unknown`` logs.
    """
    logger.error(
        "household_run_calculations_outcome_unknown",
        extra=log_extra(error_type=error.error_type),
    )
    return error_response(
        status.HTTP_500_INTERNAL_SERVER_ERROR,
        EconomyError(
            code="internal_error",
            detail=(
                "The service may have created the report run's extra "
                "calculations, but could not confirm they were written. An "
                "identical request finds them."
            ),
        ),
    )


_FAILURES = (
    *SUBMISSION_FAILURES,
    EconomyRecordNotFoundError,
    ReportRunNotFoundError,
    EconomyRerunConflictError,
    HouseholdRunCalculationsOutcomeUnknownError,
)


def add_household_run_calculation_routes(
    app: FastAPI,
    entry: EntryRuntime,
    calculations: HouseholdRunCalculationCreates | None,
    *,
    submitter: AuthorizationDependency,
) -> None:
    """Add the extra calculation route; without a service it answers 503."""
    log_string_limit = entry.runtime.config.limits.max_string_length
    router = APIRouter()

    @router.post(
        HOUSEHOLD_RUN_CALCULATIONS_PATH,
        summary="Calculate other variables of a household report run",
        description=(
            "Calculate the listed variables of each side's simulation run of "
            "the household report run, or its household across the given axes, "
            "under the run's household, policy, dynamic, year and versions. "
            "Each distinct simulation run gets one extra calculation of the "
            "same variables and axes that hasn't failed: one found is answered "
            "as it is, and one created is started by a household function "
            "call. API v1 reads the calculated household from the "
            "calculation's row."
        ),
        operation_id="create_household_run_calculations",
        status_code=status.HTTP_201_CREATED,
        response_model=HouseholdRunCalculationsCreated,
        responses=_RESPONSES,
        dependencies=[Depends(submitter)],
    )
    async def create_household_run_calculations(
        report_id: UUID,
        report_run_id: UUID,
        body: HouseholdRunCalculationRequest,
        request: Request,
    ) -> JSONResponse:
        if calculations is None:
            return not_configured_response("Household reports are not configured.")
        observability_id = entry.start_workflow_observability(request)
        try:
            created = await calculations.create_calculations(
                report_id,
                report_run_id,
                body,
                observability_context=observability_context(entry, observability_id),
            )
        except _FAILURES as error:
            return _failure_response(error, report_id, report_run_id)
        # Every other failure is still answered as the JSON 500 declared.
        except Exception as error:  # noqa: BLE001  # answered as internal_error
            return unexpected_failure_response(
                HOUSEHOLD_RUN_CALCULATIONS_PATH,
                error,
                max_characters=log_string_limit,
            )
        return JSONResponse(
            created.model_dump(mode="json"), status_code=status.HTTP_201_CREATED
        )

    app.include_router(router)
