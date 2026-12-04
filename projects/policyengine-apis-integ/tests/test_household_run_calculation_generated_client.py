"""Hermetic wire checks of household runs' variables through the generated client.

API v1 sends a household report's create and re-run with the ``variables``
their runs calculate, and sends
``POST /reports/{report_id}/runs/{report_run_id}/household-calculations``
with the variables to calculate and any axes, reading the 201 naming each
side's extra calculation, or the refusals economy reports share.
"""

from uuid import UUID

import httpx
from policyengine_api_simulation_client import AuthenticatedClient
from policyengine_api_simulation_client.api.default import (
    create_household_run_calculations,
    create_report,
    rerun_report,
)
from policyengine_api_simulation_client.models import (
    EconomyError,
    EconomyRequestUnprocessable,
    HouseholdReportRequest,
    HouseholdRunCalculationRequest,
    HouseholdRunCalculationsCreated,
    ReportRerunRequest,
    SimulationStatus,
)

BASE_URL = "https://simulation.example"
REPORT_ID = "00000000-0000-4000-8000-0000000000e1"
REPORT_RUN_ID = "00000000-0000-4000-8000-0000000000e2"
RUN_IDS = [f"00000000-0000-4000-8000-0000000000f{digit}" for digit in "1234"]
HOUSEHOLD_ID = "00000000-0000-4000-8000-0000000000bb"
POLICY_ID = "00000000-0000-4000-8000-0000000000c5"
LISTED = ["household_net_income", "employment_income"]
CALCULATION_PATH = f"/reports/{REPORT_ID}/runs/{REPORT_RUN_ID}/household-calculations"
CALCULATION_BODY = {
    "variables": ["marginal_tax_rate", "household_net_income"],
    "axes": [[{"name": "employment_income", "count": 5, "min": 0, "max": 100_000}]],
}
CREATED_CALCULATIONS = {
    "report_id": REPORT_ID,
    "report_run_id": REPORT_RUN_ID,
    "baseline": {
        "household_run_calculation_id": RUN_IDS[0],
        "simulation_run_id": RUN_IDS[1],
        "status": "pending",
    },
    "reform": {
        "household_run_calculation_id": RUN_IDS[2],
        "simulation_run_id": RUN_IDS[3],
        "status": "succeeded",
    },
}
CREATED_HOUSEHOLD_REPORT = {
    "report_id": REPORT_ID,
    "report_run_id": REPORT_RUN_ID,
    "status": "pending",
    "year": 2026,
    "baseline_simulation_id": RUN_IDS[0],
    "baseline_simulation_run_id": RUN_IDS[1],
    "reform_simulation_id": RUN_IDS[2],
    "reform_simulation_run_id": RUN_IDS[3],
}


def _client(
    status_code: int, answer_body: dict, sent: list[tuple[str, dict]]
) -> AuthenticatedClient:
    """Return a client whose every request is recorded and answered as given."""

    def answer(http_request: httpx.Request) -> httpx.Response:
        body = httpx.Response(200, content=http_request.content).json()
        sent.append((http_request.url.path, body))
        return httpx.Response(status_code, json=answer_body)

    client = AuthenticatedClient(base_url=BASE_URL, token="test")
    client.set_httpx_client(
        httpx.Client(base_url=BASE_URL, transport=httpx.MockTransport(answer))
    )
    return client


def _create_calculations(status_code: int, answer_body: dict, request: dict):
    sent: list[tuple[str, dict]] = []
    response = create_household_run_calculations.sync_detailed(
        UUID(REPORT_ID),
        UUID(REPORT_RUN_ID),
        client=_client(status_code, answer_body, sent),
        body=HouseholdRunCalculationRequest.from_dict(request),
    )
    return response, sent


def test_an_extra_calculation_is_sent_as_given_and_read_with_each_side():
    response, sent = _create_calculations(201, CREATED_CALCULATIONS, CALCULATION_BODY)

    assert sent == [(CALCULATION_PATH, CALCULATION_BODY)]
    assert isinstance(response.parsed, HouseholdRunCalculationsCreated)
    assert response.parsed.baseline.status is SimulationStatus.PENDING
    assert response.parsed.to_dict() == CREATED_CALCULATIONS


def test_an_extra_calculation_without_axes_or_a_reform_is_read_as_one():
    created = {**CREATED_CALCULATIONS, "reform": None}

    response, sent = _create_calculations(201, created, {"variables": LISTED})

    assert sent == [(CALCULATION_PATH, {"variables": LISTED})]
    assert isinstance(response.parsed, HouseholdRunCalculationsCreated)
    assert response.parsed.reform is None


def test_the_extra_calculation_refusals_are_read_with_their_codes():
    failed_run, _ = _create_calculations(
        409,
        {
            "code": "report_run_failed",
            "detail": f"Report run {REPORT_RUN_ID} failed. Re-run the report first.",
        },
        {"variables": LISTED},
    )
    unknown_run, _ = _create_calculations(
        404,
        {
            "code": "unknown_report_run",
            "detail": f"Report {REPORT_ID} has no run {REPORT_RUN_ID}.",
        },
        {"variables": LISTED},
    )
    not_household, _ = _create_calculations(
        422,
        {
            "detail": [
                {
                    "loc": ["path", "report_id"],
                    "msg": "An economy report has no household to calculate.",
                    "type": "household_calculations_not_available",
                }
            ],
            "code": "household_calculations_not_available",
        },
        {"variables": LISTED},
    )

    assert isinstance(failed_run.parsed, EconomyError)
    assert failed_run.parsed.code == "report_run_failed"
    assert isinstance(unknown_run.parsed, EconomyError)
    assert unknown_run.parsed.code == "unknown_report_run"
    assert isinstance(not_household.parsed, EconomyRequestUnprocessable)
    assert not_household.parsed.code == "household_calculations_not_available"


def test_a_household_reports_variables_are_sent_on_its_create_and_re_run():
    request = {
        "country": "us",
        "report_type": "household",
        "label": None,
        "description": None,
        "household_id": HOUSEHOLD_ID,
        "baseline": {"policy_id": None},
        "reform": {"policy_id": POLICY_ID},
        "variables": LISTED,
    }
    sent: list[tuple[str, dict]] = []
    client = _client(201, CREATED_HOUSEHOLD_REPORT, sent)

    create_report.sync_detailed(
        client=client, body=HouseholdReportRequest.from_dict(request)
    )
    rerun_report.sync_detailed(
        UUID(REPORT_ID),
        client=client,
        body=ReportRerunRequest.from_dict({"variables": LISTED}),
    )

    ((create_path, created), (rerun_path, rerun)) = sent
    assert (create_path, created) == ("/reports", request)
    assert (rerun_path, rerun["variables"]) == (f"/reports/{REPORT_ID}/runs", LISTED)
