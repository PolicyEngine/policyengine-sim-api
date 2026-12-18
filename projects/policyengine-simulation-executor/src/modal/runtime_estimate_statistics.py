"""Typical durations per kind of run, computed from production run records.

The rules (which runs count, the minimum, the fallback to the country and
where queue time applies) are described with the table's model in
``policyengine_simulation_contract.runtime_estimates``. This module imports
only the contract library, so the estimates image needs no simulation
packages.
"""

from __future__ import annotations

import statistics
from collections import defaultdict
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from policyengine_simulation_contract.installed_bundle import (
    SUPPORTED_COUNTRIES,
    CountryId,
    region_type_of,
)
from policyengine_simulation_contract.job_progress import JobExecution, JobStage
from policyengine_simulation_contract.runtime_estimates import (
    MINIMUM_RUNS_PER_ESTIMATE,
    DurationEstimate,
    RuntimeEstimate,
    RuntimeEstimateTable,
)

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence
    from datetime import datetime

# Run type per recorded ``national_execution``. The worker records it only on
# plain US national requests; every other run is one piece.
_RUN_TYPE_BY_NATIONAL_EXECUTION: Mapping[str | None, JobExecution] = {
    None: JobExecution.MONOLITHIC,
    "monolithic": JobExecution.MONOLITHIC,
    "segmented": JobExecution.SEGMENTED,
}
_COUNTRY_BY_CODE: Mapping[str, CountryId] = {
    country: country for country in SUPPORTED_COUNTRIES
}
_DECILES = 10
_NINTH_DECILE_INDEX = 8
_SECONDS_DECIMALS = 2

type RunKind = tuple[CountryId, str | None, JobExecution]


@dataclass(frozen=True)
class ProductionRun:
    """What one successful production ``run_simulation`` record says.

    ``region`` is as recorded: the country code on the segmented path and
    the resolved code on the one-piece path. A request value classifies the
    same way, as the gateway reads it. ``stage_seconds`` has each stage the
    job ended, from ``job_stage_seconds_<stage>``.
    """

    country: str | None
    region: str | None
    national_execution: str | None
    duration_seconds: float | None
    queue_seconds: float | None = None
    stage_seconds: Mapping[JobStage, float] = field(default_factory=dict)


@dataclass(frozen=True)
class RuntimeEstimateComputation:
    """The computed table, and how many runs it counted and skipped."""

    table: RuntimeEstimateTable
    counted_run_count: int
    skipped_run_count: int


def run_kind(run: ProductionRun) -> RunKind | None:
    """Return the run's country, region type and run type, or None if unknown.

    Unknown: a country the simulation API doesn't serve, a region with no
    region type or an empty one (a code that starts with a slash), a
    ``national_execution`` value it doesn't record, or no usable duration.
    """
    country = _COUNTRY_BY_CODE.get((run.country or "").strip().lower())
    if country is None:
        return None
    region_type = region_type_of(country, run.region)
    if not region_type:
        return None
    run_type = _RUN_TYPE_BY_NATIONAL_EXECUTION.get(run.national_execution)
    if run_type is None:
        return None
    if run.duration_seconds is None or run.duration_seconds < 0:
        return None
    return (country, region_type, run_type)


def compute_runtime_estimates(
    runs: Iterable[ProductionRun],
    *,
    computed_at: datetime,
    window_start: datetime,
    window_end: datetime,
) -> RuntimeEstimateComputation:
    """Return the estimate of each kind and each country with enough runs."""
    runs_by_group: defaultdict[RunKind, list[ProductionRun]] = defaultdict(list)
    counted_run_count = 0
    skipped_run_count = 0
    for run in runs:
        kind = run_kind(run)
        if kind is None:
            skipped_run_count += 1
            continue
        counted_run_count += 1
        country, _region_type, run_type = kind
        runs_by_group[kind].append(run)
        runs_by_group[(country, None, run_type)].append(run)
    estimates = [
        estimate
        for group, group_runs in runs_by_group.items()
        if (estimate := _estimate(group, group_runs)) is not None
    ]
    estimates.sort(key=_table_order)
    return RuntimeEstimateComputation(
        table=RuntimeEstimateTable(
            computed_at=computed_at,
            window_start=window_start,
            window_end=window_end,
            estimates=tuple(estimates),
        ),
        counted_run_count=counted_run_count,
        skipped_run_count=skipped_run_count,
    )


def _estimate(group: RunKind, runs: Sequence[ProductionRun]) -> RuntimeEstimate | None:
    queued_runs = [run for run in runs if run.queue_seconds is not None]
    includes_queue_time = len(queued_runs) >= MINIMUM_RUNS_PER_ESTIMATE
    sample = queued_runs if includes_queue_time else list(runs)
    if len(sample) < MINIMUM_RUNS_PER_ESTIMATE:
        return None
    totals = [
        _seconds(run.duration_seconds)
        + (_seconds(run.queue_seconds) if includes_queue_time else 0.0)
        for run in sample
    ]
    stages: dict[JobStage, DurationEstimate] = {}
    if includes_queue_time:
        stages[JobStage.QUEUED] = _duration_estimate(
            [_seconds(run.queue_seconds) for run in sample]
        )
    for stage in JobStage:
        if stage is JobStage.QUEUED:
            continue
        stage_values = [
            run.stage_seconds[stage] for run in sample if stage in run.stage_seconds
        ]
        if len(stage_values) >= MINIMUM_RUNS_PER_ESTIMATE:
            stages[stage] = _duration_estimate(stage_values)
    country, region_type, run_type = group
    return RuntimeEstimate(
        country=country,
        region_type=region_type,
        run_type=run_type,
        includes_queue_time=includes_queue_time,
        total=_duration_estimate(totals),
        stages=stages,
    )


def _seconds(value: float | None) -> float:
    # Callers pass only values ``run_kind`` or the sample selection checked.
    if value is None:
        msg = "a counted run must carry this duration"
        raise ValueError(msg)
    return value


def _duration_estimate(values: Sequence[float]) -> DurationEstimate:
    median = round(statistics.median(values), _SECONDS_DECIMALS)
    ninetieth_percentile = statistics.quantiles(values, n=_DECILES, method="inclusive")[
        _NINTH_DECILE_INDEX
    ]
    return DurationEstimate(
        median_seconds=median,
        # Interpolating between equal values can give a result just below
        # them, which rounding can then take below the median.
        p90_seconds=max(round(ninetieth_percentile, _SECONDS_DECIMALS), median),
        sample_count=len(values),
    )


def _table_order(estimate: RuntimeEstimate) -> tuple[str, str, bool, str]:
    # Country, then run type, then the country's estimate before its kinds'.
    return (
        estimate.country,
        estimate.run_type.value,
        estimate.region_type is not None,
        estimate.region_type or "",
    )
