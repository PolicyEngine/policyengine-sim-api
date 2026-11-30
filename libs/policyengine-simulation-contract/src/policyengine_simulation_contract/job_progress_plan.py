"""A job's progress plan: where each stage starts and how long it takes.

The gateway chooses one plan for each annual job when it submits the job,
and stores it in the job's metadata under ``JOB_PROGRESS_PLAN_KEY``. Every
status poll of a running job takes its ``progress``, ``progress_max`` and
expected durations from that stored plan alone, so every gateway container
gives a job the same answer, and a later update of the runtime estimates
never changes a running job.

A plan is either measured or the default for its run type:

- **Measured:** from the runtime estimates table, for the job's own kind of
  run (country, region type and run type), when that kind's estimate has a
  median for every stage of the run type, queue included. Each stage starts
  at the share of typical run time that has passed before it.
- **Default:** the run type's fixed percents (``STAGE_PROGRESS_FLOOR``),
  with no durations.

The gateway decides the run type with the executor's rule and sends it to
the worker (see ``job_run_kind``), so the worker runs the run type the plan
describes.
"""

from __future__ import annotations

import math
from itertools import pairwise
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from policyengine_simulation_contract.job_progress import (
    RUNNING_PROGRESS_CAP,
    STAGE_PROGRESS_FLOOR,
    JobExecution,
    JobProgressRecord,
    JobStage,
    parse_aware_datetime,
)
from policyengine_simulation_contract.job_run_kind import (
    job_execution_for,
    job_run_kind,
)

if TYPE_CHECKING:
    from collections.abc import Mapping
    from datetime import datetime

    from policyengine_simulation_contract.runtime_estimates import (
        RuntimeEstimate,
        RuntimeEstimateTable,
    )

# The job metadata key that holds the job's ``JobProgressPlan``.
JOB_PROGRESS_PLAN_KEY = "progress_plan"
# Added before rounding a share down, so a share such as 30% computed as
# 29.999999999999996 still starts its stage at 30.
_SHARE_ROUNDING_TOLERANCE = 1e-9


class PlannedStage(BaseModel):
    """One stage of a plan: its start percent and, if measured, its median."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    stage: JobStage
    start_percent: int = Field(ge=0, le=RUNNING_PROGRESS_CAP)
    expected_seconds: float | None = Field(default=None, ge=0, allow_inf_nan=False)


class JobProgressPlan(BaseModel):
    """Every stage of one run type, in order, with the run's expected totals.

    The totals and the sample count are present on a measured plan only.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal[1] = 1
    execution: JobExecution
    stages: tuple[PlannedStage, ...]
    expected_duration_seconds: float | None = Field(
        default=None, ge=0, allow_inf_nan=False
    )
    expected_duration_p90_seconds: float | None = Field(
        default=None, ge=0, allow_inf_nan=False
    )
    sample_count: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def _stages_of_the_run_type_in_rising_order(self) -> JobProgressPlan:
        if [planned.stage for planned in self.stages] != list(
            STAGE_PROGRESS_FLOOR[self.execution]
        ):
            msg = "a plan lists every stage of its run type, in order"
            raise ValueError(msg)
        starts = [planned.start_percent for planned in self.stages]
        if starts[0] != 0 or any(
            later <= earlier for earlier, later in pairwise(starts)
        ):
            msg = "stages start at 0 and each later stage starts higher"
            raise ValueError(msg)
        return self


def default_progress_plan(execution: JobExecution) -> JobProgressPlan:
    """Return the run type's plan from the fixed percents, with no durations."""
    return JobProgressPlan(
        execution=execution,
        stages=tuple(
            PlannedStage(stage=stage, start_percent=start_percent)
            for stage, start_percent in STAGE_PROGRESS_FLOOR[execution].items()
        ),
    )


def _measured_start_percents(medians: list[float]) -> list[int]:
    """Return each stage's start: the share of the summed medians before it.

    Shares are rounded down. Every stage gets at least one percent, and no
    stage starts above ``RUNNING_PROGRESS_CAP``.
    """
    total_seconds = sum(medians)
    starts = [0]
    passed_seconds = medians[0]
    for index in range(1, len(medians)):
        # Divided first, so a huge duration can't overflow to infinity.
        share_percent = 100 * (passed_seconds / total_seconds)
        lowest = starts[-1] + 1
        highest = RUNNING_PROGRESS_CAP - (len(medians) - 1 - index)
        starts.append(
            min(
                max(math.floor(share_percent + _SHARE_ROUNDING_TOLERANCE), lowest),
                highest,
            )
        )
        passed_seconds += medians[index]
    return starts


def measured_progress_plan(estimate: RuntimeEstimate) -> JobProgressPlan | None:
    """Return the plan an estimate gives, or None if it can't place every stage.

    The estimate must have a finite median for every stage of its run type,
    queue included, a finite and positive sum of them, and finite totals.
    """
    stages = list(STAGE_PROGRESS_FLOOR[estimate.run_type])
    medians = []
    for stage in stages:
        duration = estimate.stages.get(stage)
        if duration is None or not math.isfinite(duration.median_seconds):
            return None
        medians.append(duration.median_seconds)
    summed_seconds = sum(medians)
    total = estimate.total
    if not (math.isfinite(summed_seconds) and summed_seconds > 0) or not (
        math.isfinite(total.median_seconds) and math.isfinite(total.p90_seconds)
    ):
        return None
    return JobProgressPlan(
        execution=estimate.run_type,
        stages=tuple(
            PlannedStage(stage=stage, start_percent=start, expected_seconds=median)
            for stage, start, median in zip(
                stages, _measured_start_percents(medians), medians, strict=True
            )
        ),
        expected_duration_seconds=total.median_seconds,
        expected_duration_p90_seconds=total.p90_seconds,
        sample_count=total.sample_count,
    )


def choose_progress_plan(
    request: Mapping[str, Any], *, table: RuntimeEstimateTable | None
) -> JobProgressPlan:
    """Return the plan for an annual job's request.

    The kind's measured plan when ``table`` has a complete estimate for the
    request's own country, region type and run type; else the run type's
    default plan. ``table`` is None when there is no current table.
    """
    execution = job_execution_for(request)
    kind = job_run_kind(request)
    if table is not None and kind is not None and kind.region_type is not None:
        for estimate in table.estimates:
            if estimate.kind() == (kind.country, kind.region_type, execution):
                measured = measured_progress_plan(estimate)
                if measured is not None:
                    return measured
    return default_progress_plan(execution)


def _seconds_between(earlier: datetime, later: datetime) -> float:
    """Return the seconds from ``earlier`` to ``later``, at least 0.

    The worker and the gateway read different machines' clocks, so a start
    after the answer can only mean the clocks differ.
    """
    return round(max((later - earlier).total_seconds(), 0.0), 2)


def _plan_fields(
    plan: JobProgressPlan, record: JobProgressRecord | None
) -> dict[str, Any]:
    """Return the plan's fields for the job's current stage, or none.

    None when the worker recorded another run type than the plan's, or a
    stage the plan doesn't have.
    """
    if record is not None and record.execution not in (None, plan.execution):
        return {}
    stage = JobStage.QUEUED if record is None else record.stage
    stages = [planned.stage for planned in plan.stages]
    if stage not in stages:
        return {}
    index = stages.index(stage)
    planned = plan.stages[index]
    if index + 1 < len(plan.stages):
        progress_max = plan.stages[index + 1].start_percent - 1
    else:
        progress_max = RUNNING_PROGRESS_CAP
    return {
        "progress": planned.start_percent,
        "progress_max": progress_max,
        "stage_expected_seconds": planned.expected_seconds,
        "expected_duration_seconds": plan.expected_duration_seconds,
        "expected_duration_p90_seconds": plan.expected_duration_p90_seconds,
        "estimate_sample_count": plan.sample_count,
    }


def running_job_fields(
    *,
    plan: JobProgressPlan | None,
    record: JobProgressRecord | None,
    submitted_at: object,
    answered_at: datetime,
) -> dict[str, Any]:
    """Build a running job's percents, expected durations and elapsed times.

    ``plan`` is the job's stored plan, None for a job submitted before plans
    were stored. ``record`` is the job's stage record, None while it is
    queued. ``submitted_at`` is the job metadata's submission time, and
    ``answered_at`` the time the status answer measures elapsed times at.
    Returns JSON-ready values and omits every field without one.
    """
    submitted = parse_aware_datetime(submitted_at)
    stage_started = submitted if record is None else record.stage_started_at
    fields: dict[str, Any] = {} if plan is None else _plan_fields(plan, record)
    if submitted is not None:
        fields["elapsed_seconds"] = _seconds_between(submitted, answered_at)
    if stage_started is not None:
        fields["stage_elapsed_seconds"] = _seconds_between(stage_started, answered_at)
    return {key: value for key, value in fields.items() if value is not None}
