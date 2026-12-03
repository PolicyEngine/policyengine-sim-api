"""Typed context and child request helpers for budget-window batches."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from policyengine_simulation_contract.gateway_models import (
    BudgetWindowBatchRequest,
    PolicyEngineBundle,
)
from policyengine_simulation_contract.job_run_kind import (
    should_run_segmented_national,
)
from policyengine_simulation_contract.report_type import (
    BUDGET_WINDOW_YEAR_REPORT_TYPE,
    REPORT_TYPE_PARAM,
)
from src.modal.fanout import build_child_payload

BATCH_ONLY_FIELDS = {
    "version",
    "start_year",
    "window_size",
    "max_parallel",
    "target",
    "_metadata",
    "_telemetry",
}


@dataclass(frozen=True)
class BudgetWindowBatchContext:
    """Resolved parent batch execution context."""

    batch_job_id: str
    request: BudgetWindowBatchRequest
    resolved_version: str
    resolved_app_name: str
    bundle: PolicyEngineBundle
    raw_params: dict[str, Any]


@dataclass(frozen=True)
class ChildSimulationRequest:
    """Expanded single-year child simulation request."""

    simulation_year: str
    payload: dict[str, Any]


@dataclass
class ChildSimulationHandle:
    """Tracked child job handle for a single simulation year."""

    simulation_year: str
    job_id: str
    call: Any | None = None


def build_batch_context(
    params: dict[str, Any],
    *,
    batch_job_id: str,
) -> BudgetWindowBatchContext:
    """Validate batch params and the gateway's routing ``_metadata`` into a context.

    Raises ValueError when ``_metadata`` lacks the resolved app name, the
    resolved version, or the PolicyEngine bundle.
    """
    request = BudgetWindowBatchRequest.model_validate(params)
    metadata = params.get("_metadata")
    if not isinstance(metadata, dict):
        msg = "Missing internal batch metadata"
        raise ValueError(msg)  # noqa: TRY004  # documented ValueError for malformed batch metadata, raised across the run_budget_window_batch Modal boundary

    resolved_app_name = metadata.get("resolved_app_name")
    resolved_version = metadata.get("resolved_version")
    bundle_payload = metadata.get("policyengine_bundle")

    if not isinstance(resolved_app_name, str) or not resolved_app_name:
        msg = "Missing resolved_app_name in batch metadata"
        raise ValueError(msg)
    if not isinstance(resolved_version, str) or not resolved_version:
        msg = "Missing resolved_version in batch metadata"
        raise ValueError(msg)
    if not isinstance(bundle_payload, dict):
        msg = "Missing policyengine_bundle in batch metadata"
        raise ValueError(msg)  # noqa: TRY004  # documented ValueError for malformed batch metadata, raised across the run_budget_window_batch Modal boundary

    return BudgetWindowBatchContext(
        batch_job_id=batch_job_id,
        request=request,
        resolved_version=resolved_version,
        resolved_app_name=resolved_app_name,
        bundle=PolicyEngineBundle.model_validate(bundle_payload),
        raw_params=params,
    )


def build_child_simulation_request(
    context: BudgetWindowBatchContext,
    *,
    simulation_year: str,
) -> ChildSimulationRequest:
    """Build the single-year child request for ``simulation_year``.

    Batch-only fields are stripped, and ``report_type`` names the request a
    year of a multi-year report. The year splits by region group under the
    rule a single-year request follows (``should_run_segmented_national``).
    ``segmented`` is set on every year to the rule's answer: ``true`` when
    the year splits (a plain US nationwide year without labour-supply
    responses or ``segmented: false``), ``false`` for every other year, as
    before. The batch runs at most ``max_running_years`` years at once.
    """
    payload = build_child_payload(
        context.raw_params,
        strip_fields=BATCH_ONLY_FIELDS,
        overrides={
            # Recorded with the year's run, which the run-times summary then
            # leaves out of the single-year rows.
            REPORT_TYPE_PARAM: BUDGET_WINDOW_YEAR_REPORT_TYPE,
            "time_period": simulation_year,
        },
    )
    payload["segmented"] = should_run_segmented_national(payload)

    return ChildSimulationRequest(
        simulation_year=simulation_year,
        payload=payload,
    )
