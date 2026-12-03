"""Tests for budget-window batch context helpers."""

from typing import Any

import pytest
from policyengine_simulation_contract.gateway_models import (
    BudgetWindowBatchRequest,
    PolicyEngineBundle,
)
from policyengine_simulation_contract.job_run_kind import (
    should_run_segmented_national,
)
from src.modal.budget_window_context import (
    build_batch_context,
    build_child_simulation_request,
)

LABOR_SUPPLY_REFORM = {
    "gov.simulation.labor_supply_responses.elasticities.income.all": {
        "2026-01-01.2100-12-31": -0.05
    }
}


def _build_parent_payload(
    **request_overrides: Any,
) -> tuple[BudgetWindowBatchRequest, dict[str, Any]]:
    request_fields = {
        "country": "us",
        "region": "us",
        "start_year": "2026",
        "window_size": 3,
        "max_parallel": 2,
        "scope": "macro",
        "reform": {},
        "_telemetry": {
            "submission_claim_id": "proc-123",
            "capture_mode": "disabled",
        },
    }
    request = BudgetWindowBatchRequest(**{**request_fields, **request_overrides})
    # The gateway leaves unset fields out of the batch payload.
    payload = request.model_dump(mode="json", exclude={"telemetry"}, exclude_none=True)
    payload["version"] = "1.500.0"
    payload["_telemetry"] = request.telemetry.model_dump(mode="json")
    payload["_metadata"] = {
        "resolved_version": "1.500.0",
        "resolved_app_name": "policyengine-simulation-py4-10-0",
        "policyengine_bundle": PolicyEngineBundle(model_version="1.500.0").model_dump(
            mode="json"
        ),
    }
    return request, payload


def test_build_batch_context_extracts_request_and_metadata():
    _, payload = _build_parent_payload()

    context = build_batch_context(payload, batch_job_id="parent-123")

    assert context.batch_job_id == "parent-123"
    assert context.request.country == "us"
    assert context.request.region == "us"
    assert context.request.start_year == "2026"
    assert context.request.window_size == 3
    assert context.request.max_parallel == 2
    assert context.request.telemetry is not None
    assert context.request.telemetry.submission_claim_id == "proc-123"
    assert context.resolved_version == "1.500.0"
    assert context.resolved_app_name == "policyengine-simulation-py4-10-0"
    assert context.bundle == PolicyEngineBundle(model_version="1.500.0")


def test_build_child_simulation_request_removes_batch_only_fields():
    _, payload = _build_parent_payload()
    context = build_batch_context(payload, batch_job_id="parent-123")

    child_request = build_child_simulation_request(
        context,
        simulation_year="2028",
    )

    assert child_request.simulation_year == "2028"
    assert child_request.payload["time_period"] == "2028"
    assert child_request.payload["region"] == "us"
    assert child_request.payload["scope"] == "macro"
    assert "_telemetry" in child_request.payload
    assert "version" not in child_request.payload
    assert "start_year" not in child_request.payload
    assert "window_size" not in child_request.payload
    assert "max_parallel" not in child_request.payload
    assert "target" not in child_request.payload
    assert "_metadata" not in child_request.payload


def _year_request(**request_overrides: Any) -> dict[str, Any]:
    """Return the 2028 year request of a window built with ``request_overrides``."""
    _, payload = _build_parent_payload(**request_overrides)
    context = build_batch_context(payload, batch_job_id="parent-123")
    return build_child_simulation_request(context, simulation_year="2028").payload


def test_a_plain_us_national_year_runs_in_segments():
    """A year follows the same split rule as a single-year nationwide report.

    The year's request says ``segmented: true``, so its run record shows the
    split.
    """
    year_request = _year_request()

    assert year_request["segmented"] is True
    assert should_run_segmented_national(year_request) is True


@pytest.mark.parametrize(
    "request_overrides",
    [
        pytest.param({"region": "state/ca"}, id="state"),
        pytest.param({"country": "uk", "region": "uk"}, id="uk"),
        pytest.param({"segmented": False}, id="segmented-false"),
        pytest.param({"reform": LABOR_SUPPLY_REFORM}, id="labour-supply-reform"),
    ],
)
def test_a_year_the_split_rule_excludes_runs_in_one_container(request_overrides):
    year_request = _year_request(**request_overrides)

    assert year_request["segmented"] is False
    assert should_run_segmented_national(year_request) is False


@pytest.mark.parametrize(
    ("country", "region"),
    [("us", "us"), ("us", "state/ca"), ("uk", "uk")],
    ids=["us-national", "us-state", "uk"],
)
def test_build_child_simulation_request_marks_every_year_as_a_budget_window_year(
    country, region
):
    """Each year's run record names it a year of a multi-year report.

    The worker records the request's ``report_type``, and the run-times
    summary leaves ``budget_window_year`` records out, whatever the window's
    country or region and whether or not the year runs in segments.
    """
    year_request = _year_request(country=country, region=region)

    assert year_request.get("report_type") == "budget_window_year"
