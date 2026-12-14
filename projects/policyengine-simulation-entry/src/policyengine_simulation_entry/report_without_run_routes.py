"""``POST /reports/without-run``: find or create a report by key, with no run.

API v1's one-time migration (D4 · 0) creates each saved report's report
this way: the migration starts no calculation, and app v3 starts a
report's first run when someone opens it (``POST /reports/{report_id}/runs``).
The route takes ``POST /reports``' body (permission ``simulation:submit``)
and finds or creates the economy, budget-window or household report and its
simulations by the keys ``POST /reports`` uses, answering 201 with the
report's ID, its type and its simulations' IDs (a budget window's: every
year's). It creates no run and starts no Modal call; a report found keeps
whatever runs it has (``reports_without_run``).

It refuses what ``POST /reports`` refuses, with the same codes, before
writing anything: 400 for a row the request names, or a function it needs,
that is missing; 422 for fields or stored values that cannot be calculated,
for ``include_cliffs: true`` (``cliffs_not_available``) and for a household
report's ``variables`` (``variables_not_available``); 503 with
``Retry-After`` when the service is not configured or the v2 version
manifest or the database cannot be read. A 500 (``internal_error``) may
follow a write, as ``POST /reports``' does.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Protocol

from fastapi import APIRouter, Depends, Request, status
from fastapi.responses import JSONResponse

from policyengine_simulation_entry.economy_api_models import (
    EconomyError,
    EconomyRequestUnprocessable,
)
from policyengine_simulation_entry.economy_routes import (
    FORBIDDEN_ANSWER,
    RETRY_AFTER_HEADER,
    SUBMISSION_FAILURES,
    call_request_id_for,
    not_configured_response,
    submission_failure_response,
    unexpected_failure_response,
)
from policyengine_simulation_entry.household_report_api_models import (
    HouseholdReportRequest,
)
from policyengine_simulation_entry.report_api_models import ReportRequest
from policyengine_simulation_entry.report_request_errors import ReportRequestRoute
from policyengine_simulation_entry.report_without_run_api_models import (
    ReportWithoutRunCreated,
)
from policyengine_simulation_entry.requested_versions import (
    REQUESTED_VERSIONS_REFUSED,
    REQUESTED_WORKER,
)

if TYPE_CHECKING:
    from fastapi import FastAPI

    from policyengine_simulation_entry.auth import AuthorizationDependency
    from policyengine_simulation_entry.budget_window_api_models import (
        BudgetWindowReportRequest,
    )
    from policyengine_simulation_entry.economy_api_models import EconomyReportRequest
    from policyengine_simulation_entry.entry_runtime import EntryRuntime

REPORTS_WITHOUT_RUN_PATH = "/reports/without-run"

_ERROR_ANSWER = {"model": EconomyError}
_RESPONSES: dict[int | str, dict[str, Any]] = {
    201: {
        "description": (
            "The report and its simulations, found by the key POST /reports "
            "uses or created, with no run created and nothing started; a "
            "budget window's every year's simulations"
        )
    },
    400: {
        "description": (
            "A row the request names, or a function it needs, is missing, the "
            f"catalog disagrees with the worker, {REQUESTED_VERSIONS_REFUSED}; "
            "nothing was written. The codes are POST /reports' own"
        ),
        **_ERROR_ANSWER,
    },
    403: FORBIDDEN_ANSWER,
    422: {
        "description": (
            "The request's fields, or the stored policies and dynamics it "
            "names, cannot be calculated; nothing was written. Stored values "
            "carry POST /reports' codes; include_cliffs: true is refused "
            "with cliffs_not_available, and a household report's variables "
            "with variables_not_available"
        ),
        "model": EconomyRequestUnprocessable,
    },
    500: {
        "description": (
            "The service failed unexpectedly, or could not confirm its rows "
            "were written (internal_error), possibly after creating the report"
        ),
        **_ERROR_ANSWER,
    },
    503: {
        "description": (
            "Economy or household reports are not configured, or the v2 "
            "version manifest or the database cannot be read; nothing was "
            "written. Retry after Retry-After seconds"
        ),
        "headers": RETRY_AFTER_HEADER,
        **_ERROR_ANSWER,
    },
}


class EconomyReportsWithoutRunService(Protocol):
    """Create economy and budget-window reports without a run."""

    async def create_report_without_run(
        self,
        request: EconomyReportRequest | BudgetWindowReportRequest,
        *,
        request_id: str,
    ) -> ReportWithoutRunCreated:
        """Find or create the report and its simulations by key, starting nothing.

        ``request_id`` is the call's, with which a budget window's first
        year's calculation input is checked.
        """
        ...


class HouseholdReportsWithoutRunService(Protocol):
    """Create household reports without a run."""

    async def create_report_without_run(
        self, request: HouseholdReportRequest
    ) -> ReportWithoutRunCreated:
        """Find or create the report and its simulations by key, starting nothing."""
        ...


def add_report_without_run_routes(
    app: FastAPI,
    entry: EntryRuntime,
    economy_reports: EconomyReportsWithoutRunService | None,
    household_reports: HouseholdReportsWithoutRunService | None,
    *,
    submitter: AuthorizationDependency,
) -> None:
    """Add ``POST /reports/without-run``; without a service it answers 503."""
    log_string_limit = entry.runtime.config.limits.max_string_length
    router = APIRouter(route_class=ReportRequestRoute)

    @router.post(
        REPORTS_WITHOUT_RUN_PATH,
        summary="Create an economy, budget-window or household report without a run",
        description=(
            "Find or create a report and its simulations by the key POST "
            f"/reports uses, on the catalog of {REQUESTED_WORKER}, "
            "with no run and no calculation started: a report found "
            "keeps whatever runs it has. The body is POST /reports' own. A "
            "report created this way gets its first run from POST /reports "
            "with the same body or from POST /reports/{report_id}/runs. "
            "include_cliffs: true is refused, since no run is created."
        ),
        operation_id="create_report_without_run",
        status_code=status.HTTP_201_CREATED,
        response_model=ReportWithoutRunCreated,
        responses=_RESPONSES,
        dependencies=[Depends(submitter)],
    )
    async def create_report_without_run(
        body: ReportRequest, request: Request
    ) -> JSONResponse:
        # The create isn't awaited until the try below, which answers its failures.
        if isinstance(body, HouseholdReportRequest):
            if household_reports is None:
                return not_configured_response("Household reports are not configured.")
            entry.start_workflow_observability(request)
            creating = household_reports.create_report_without_run(body)
        else:
            if economy_reports is None:
                return not_configured_response()
            entry.start_workflow_observability(request)
            creating = economy_reports.create_report_without_run(
                body, request_id=call_request_id_for(request)
            )
        try:
            created = await creating
        except SUBMISSION_FAILURES as error:
            return submission_failure_response(error, "report")
        # Every other failure is still answered as the JSON 500 declared.
        except Exception as error:  # noqa: BLE001  # answered as internal_error
            return unexpected_failure_response(
                REPORTS_WITHOUT_RUN_PATH, error, max_characters=log_string_limit
            )
        return JSONResponse(
            created.model_dump(mode="json"), status_code=status.HTTP_201_CREATED
        )

    app.include_router(router)
