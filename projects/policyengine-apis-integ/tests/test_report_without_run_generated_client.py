"""Hermetic wire checks of a report created without a run (D4 · 0).

API v1's one-time migration sends each saved report's request to
``POST /reports/without-run`` through the generated client, with
``POST /reports``' own body, and reads the 201 naming the report and its
simulations (a budget window's: every year's), or the error answers
``POST /reports`` shares.
"""

import httpx
import pytest
from policyengine_api_simulation_client import AuthenticatedClient
from policyengine_api_simulation_client.api.default import create_report_without_run
from policyengine_api_simulation_client.models import (
    BudgetWindowReportRequest,
    EconomyError,
    EconomyReportRequest,
    EconomyRequestUnprocessable,
    HouseholdReportRequest,
    ReportWithoutRunCreated,
)

REPORT_ID = "00000000-0000-4000-8000-0000000000e1"
SIDE_IDS = [f"00000000-0000-4000-8000-0000000000f{digit}" for digit in "1234"]
POLICY_ID = "00000000-0000-4000-8000-0000000000c5"
HOUSEHOLD_ID = "00000000-0000-4000-8000-0000000000bb"
# The bodies API v1 sends, as it sends them to POST /reports.
ECONOMY_BODY = {
    "country": "us",
    "report_type": "economy",
    "label": "A larger child tax credit",
    "description": None,
    "year": 2026,
    "region_code": "us",
    "baseline": {"policy_id": None, "dynamic_id": None},
    "reform": {"policy_id": POLICY_ID, "dynamic_id": None},
    "include_cliffs": False,
}
WINDOW_BODY = {
    "country": "us",
    "report_type": "budget_window",
    "label": "A two-year budget window",
    "description": None,
    "year": 2026,
    "budget_window_size": 2,
    "region_code": "us",
    "baseline": {"policy_id": None, "dynamic_id": None},
    "reform": {"policy_id": POLICY_ID, "dynamic_id": None},
}
HOUSEHOLD_BODY = {
    "country": "us",
    "report_type": "household",
    "label": "One family's credit",
    "description": None,
    "household_id": HOUSEHOLD_ID,
    "baseline": {"policy_id": None, "dynamic_id": None},
    "reform": None,
}
CREATED_ECONOMY_REPORT = {
    "report_id": REPORT_ID,
    "report_type": "economy",
    "baseline_simulation_id": SIDE_IDS[0],
    "reform_simulation_id": SIDE_IDS[1],
}
CREATED_WINDOW = {
    "report_id": REPORT_ID,
    "report_type": "budget_window",
    "baseline_simulation_id": SIDE_IDS[0],
    "reform_simulation_id": SIDE_IDS[1],
    "years": [
        {
            "year": 2026,
            "baseline_simulation_id": SIDE_IDS[0],
            "reform_simulation_id": SIDE_IDS[1],
        },
        {
            "year": 2027,
            "baseline_simulation_id": SIDE_IDS[2],
            "reform_simulation_id": SIDE_IDS[3],
        },
    ],
}
CREATED_HOUSEHOLD_REPORT = {
    "report_id": REPORT_ID,
    "report_type": "household",
    "baseline_simulation_id": SIDE_IDS[0],
    "reform_simulation_id": None,
}
REQUEST_MODELS = {
    "economy": EconomyReportRequest,
    "budget_window": BudgetWindowReportRequest,
    "household": HouseholdReportRequest,
}


def _create(status_code: int, answer: dict, body: dict = ECONOMY_BODY):
    """Send ``body`` through the client; return the response and what was sent."""
    sent: list[httpx.Request] = []

    def respond(http_request: httpx.Request) -> httpx.Response:
        sent.append(http_request)
        return httpx.Response(status_code, json=answer)

    client = AuthenticatedClient(base_url="https://simulation.example", token="test")
    client.set_httpx_client(
        httpx.Client(
            base_url="https://simulation.example",
            transport=httpx.MockTransport(respond),
        )
    )
    request_model = REQUEST_MODELS[body["report_type"]]
    response = create_report_without_run.sync_detailed(
        client=client, body=request_model.from_dict(body)
    )
    return response, sent


@pytest.mark.parametrize(
    "body", [ECONOMY_BODY, WINDOW_BODY, HOUSEHOLD_BODY], ids=REQUEST_MODELS
)
def test_a_report_without_a_run_is_sent_to_its_route_as_given(body):
    _, sent = _create(201, CREATED_ECONOMY_REPORT, body)

    (http_request,) = sent
    assert (http_request.method, http_request.url.path) == (
        "POST",
        "/reports/without-run",
    )
    assert httpx.Response(200, content=http_request.content).json() == body


def test_a_created_report_is_read_with_its_simulations_and_no_years():
    response, _ = _create(201, CREATED_ECONOMY_REPORT)

    assert isinstance(response.parsed, ReportWithoutRunCreated)
    assert str(response.parsed.report_id) == REPORT_ID
    assert response.parsed.to_dict() == CREATED_ECONOMY_REPORT


def test_a_created_budget_window_is_read_with_each_years_simulations():
    response, _ = _create(201, CREATED_WINDOW, WINDOW_BODY)

    assert isinstance(response.parsed, ReportWithoutRunCreated)
    assert isinstance(response.parsed.years, list)
    assert [year.year for year in response.parsed.years] == [2026, 2027]
    assert response.parsed.to_dict() == CREATED_WINDOW


def test_a_created_household_report_of_the_baseline_alone_has_no_reform():
    response, _ = _create(201, CREATED_HOUSEHOLD_REPORT, HOUSEHOLD_BODY)

    assert isinstance(response.parsed, ReportWithoutRunCreated)
    assert response.parsed.reform_simulation_id is None
    assert response.parsed.to_dict() == CREATED_HOUSEHOLD_REPORT


@pytest.mark.parametrize(
    ("status_code", "answer", "model"),
    [
        (400, {"code": "unknown_region", "detail": "No region."}, EconomyError),
        (
            422,
            {
                "detail": [
                    {
                        "loc": ["body", "include_cliffs"],
                        "msg": "No cliffs without a run.",
                        "type": "cliffs_not_available",
                    }
                ],
                "code": "cliffs_not_available",
            },
            EconomyRequestUnprocessable,
        ),
        (
            503,
            {"code": "manifest_unavailable", "detail": "No manifest."},
            EconomyError,
        ),
    ],
    ids=["refused", "cliffs", "unavailable"],
)
def test_a_refused_report_without_a_run_is_read_with_its_code(
    status_code, answer, model
):
    response, _ = _create(status_code, answer)

    parsed = response.parsed
    assert isinstance(parsed, (EconomyError, EconomyRequestUnprocessable))
    assert isinstance(parsed, model)
    assert parsed.to_dict()["code"] == answer["code"]
