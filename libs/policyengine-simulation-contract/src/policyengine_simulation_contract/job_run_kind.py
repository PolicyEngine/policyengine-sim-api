"""The kind of run an annual economy job's request asks for.

Runtime estimates are grouped by country, region type and run type, so the
gateway classifies each job's request this way when it chooses the job's
progress plan at submission (``job_progress_plan``).

The run type rule lives here so the executor, which runs the job, and the
gateway, which chooses the plan, read one rule. For a plain US national
request the gateway also sends its decision to the worker as ``segmented``;
``segmented: false`` makes every worker run in one piece. A worker built
with an older copy of the rule could still run in one piece where the
gateway chose segments; the job then reports its stage without percents.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ConfigDict

from policyengine_simulation_contract.installed_bundle import (
    SUPPORTED_COUNTRIES,
    region_type_of,
)
from policyengine_simulation_contract.job_progress import JobExecution

if TYPE_CHECKING:
    from collections.abc import Mapping

# Reforms under this prefix activate labor-supply behavioral responses.
# policyengine decides LSR activity from simulation.policy — which the
# reduce's stand-in simulations do not carry — so an LSR reform through the
# reduce would silently report labor_supply_response as all zeros. Worse,
# the naive fix (attaching the policy to the stand-ins) mislabels the LSR
# decile splits: the transported household_income_decile column is computed
# per region group, not nationally. Until the reduce recomputes national
# deciles and is validated for LSR, these reforms run monolithic.
LSR_PARAMETER_PREFIX = "gov.simulation.labor_supply_responses"


def _activates_labor_supply_response(params: Mapping[str, Any]) -> bool:
    for policy_key in ("reform", "baseline"):
        policy = params.get(policy_key)
        if isinstance(policy, dict) and any(
            str(name).startswith(LSR_PARAMETER_PREFIX) for name in policy
        ):
            return True
    return False


def _is_macro(params: Mapping[str, Any]) -> bool:
    return str(params.get("scope") or "").lower() == "macro"


def is_plain_national_macro(params: Mapping[str, Any]) -> bool:
    """Return whether ``params`` has the request SHAPE of a plain US national macro run.

    Ignores the eligibility knobs (see ``should_run_segmented_national``).
    National is spelled two ways in the wild: region omitted (the sim API's
    own convention) and ``region: "us"`` (what API v1 sends on every
    national run). Both must match, mirroring the worker's normalisation
    (``_normalise_region_code``: None/empty/"us" -> country).
    """
    country = str(params.get("country") or "us").lower()
    if country != "us":
        return False
    if not _is_macro(params):
        return False
    if params.get("region_group"):
        return False
    region = str(params.get("region") or "").strip().lower()
    return region in ("", country)


def should_run_segmented_national(params: Mapping[str, Any]) -> bool:
    """Return True when a request should fan out across the national partition.

    Eligible: a plain US national macro shape, not opted out via
    ``segmented: false``. Falls back to monolithic for ``include_cliffs``
    (cliff-variable reconstruction through the reduce is not yet validated)
    and for labor-supply-response reforms (see ``LSR_PARAMETER_PREFIX``).
    Only the US has a national partition, and the plain national shape is
    US only.
    """
    if not is_plain_national_macro(params):
        return False
    if params.get("segmented") is False:
        return False
    if params.get("include_cliffs"):
        return False
    return not _activates_labor_supply_response(params)


def job_execution_for(params: Mapping[str, Any]) -> JobExecution:
    """Return the run type the executor chooses for an annual job's request."""
    if should_run_segmented_national(params):
        return JobExecution.SEGMENTED
    return JobExecution.MONOLITHIC


class JobRunKind(BaseModel):
    """The country, region type and run type of one annual economy job.

    ``region_type`` is None when the region code names no known type; the
    run type is still known then.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    country: str
    region_type: str | None
    execution: JobExecution


def job_run_kind(params: Mapping[str, Any]) -> JobRunKind | None:
    """Return the kind of run an annual job's request asks for, or None.

    None for a request the runtime estimates do not describe: a scope other
    than macro, a local-area breakdown, a run of chosen region groups, or a
    country this library does not support.
    """
    country = str(params.get("country") or "").strip().lower()
    if country not in SUPPORTED_COUNTRIES:
        return None
    if not _is_macro(params):
        return None
    if params.get("breakdown") is not None or params.get("region_group"):
        return None
    region = params.get("region")
    return JobRunKind(
        country=country,
        region_type=region_type_of(
            country, region if isinstance(region, str) else None
        ),
        execution=job_execution_for(params),
    )
