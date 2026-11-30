"""Runtime estimate fields of a running annual job's status.

The gateway adds these to ``GET /jobs/{job_id}`` for a running job whose
worker reports stages and whose kind of run has an estimate (see
``runtime_estimates``). They replace the fixed stage percents of
``job_progress.STAGE_PROGRESS_FLOOR`` with the measured share of run time
that has passed when each stage starts, wherever every stage of the run
type has a measured median.

The elapsed times are measured on the server when it answers, so a client
adds the time since the response arrived and never compares its own clock
with the server's.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any

from policyengine_simulation_contract.job_progress import (
    RUNNING_PROGRESS_CAP,
    JobProgressRecord,
    JobStage,
    measured_stage_progress_floors,
    parse_aware_datetime,
)

if TYPE_CHECKING:
    from collections.abc import Mapping
    from datetime import datetime

    from policyengine_simulation_contract.runtime_estimates import RuntimeEstimate


def _finite_seconds(seconds: float | None) -> float | None:
    """Return ``seconds``, or None for a value JSON can't carry.

    The table model accepts an infinite duration; a response with one would
    fail to serialize.
    """
    if seconds is None or not math.isfinite(seconds):
        return None
    return seconds


def _seconds_between(earlier: datetime, later: datetime) -> float:
    """Return the seconds from ``earlier`` to ``later``, at least 0.

    The worker and the gateway read different machines' clocks, so a start
    after the answer can only mean the clocks differ.
    """
    return round(max((later - earlier).total_seconds(), 0.0), 2)


def _measured_progress_range(
    floors: Mapping[JobStage, int], stage: JobStage
) -> tuple[int, int] | None:
    """Return ``progress`` and ``progress_max`` for ``stage``, or None."""
    if stage not in floors:
        return None
    stages = list(floors)
    index = stages.index(stage)
    if index + 1 < len(stages):
        limit = floors[stages[index + 1]] - 1
    else:
        limit = RUNNING_PROGRESS_CAP
    return floors[stage], limit


def job_estimate_fields(
    *,
    record: JobProgressRecord | None,
    submitted_at: object,
    estimate: RuntimeEstimate,
    answered_at: datetime,
) -> dict[str, Any]:
    """Build a running job's estimate fields, and its measured stage percents.

    ``record`` is the job's stage record, or None while it is queued.
    ``estimate`` is the estimate of the job's kind of run, for the run type
    the worker recorded or, before that, the one the gateway predicted.
    ``submitted_at`` is the job metadata's submission time.

    Returns JSON-ready values and omits every field without one. Includes
    ``progress`` and ``progress_max`` only where the estimate places every
    stage of its run type; otherwise the fixed percents stand.
    """
    stage = JobStage.QUEUED if record is None else record.stage
    submitted = parse_aware_datetime(submitted_at)
    stage_started = submitted if record is None else record.stage_started_at
    stage_estimate = estimate.stages.get(stage)
    fields: dict[str, Any] = {
        "expected_duration_seconds": _finite_seconds(estimate.total.median_seconds),
        "expected_duration_p90_seconds": _finite_seconds(estimate.total.p90_seconds),
        "stage_expected_seconds": None
        if stage_estimate is None
        else _finite_seconds(stage_estimate.median_seconds),
        "elapsed_seconds": None
        if submitted is None
        else _seconds_between(submitted, answered_at),
        "stage_elapsed_seconds": None
        if stage_started is None
        else _seconds_between(stage_started, answered_at),
        "estimate_sample_count": estimate.total.sample_count,
    }
    floors = measured_stage_progress_floors(
        estimate.run_type,
        {
            measured_stage: duration.median_seconds
            for measured_stage, duration in estimate.stages.items()
        },
    )
    progress_range = None if floors is None else _measured_progress_range(floors, stage)
    if progress_range is not None:
        fields["progress"], fields["progress_max"] = progress_range
    return {key: value for key, value in fields.items() if value is not None}
