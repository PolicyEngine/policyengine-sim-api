"""Typical durations of annual economy jobs, measured from production runs.

The scheduled Modal app ``policyengine-simulation-runtime-estimates`` reads
the successful production ``run_simulation`` records of the last 30 days once
a day. It stores one ``RuntimeEstimateTable`` in the Modal Dict
``RUNTIME_ESTIMATES_DICT_NAME`` of its own Modal environment, under
``RUNTIME_ESTIMATE_TABLE_KEY``, replacing the previous one only when the
whole table was computed. Both environments compute from production records.
The gateway reads the same model (see ``runtime_estimates_state``).

A kind of run is its country, its region type (``region_type_of``, the rule
the gateway classifies a request with) and its run type (``JobExecution``).
UK local-area breakdown runs are left out: they record the UK as their
region but load another dataset.
The table holds an estimate for each kind with at least
``MINIMUM_RUNS_PER_ESTIMATE`` runs, and one for each country and run type
across every region type, its ``region_type`` None. ``estimate_for`` falls
back to the country's estimate for a kind without one of its own.

All of an estimate's figures come from one set of runs. When at least the
minimum carry a queue time (``job_queue_seconds``, which the gateway's annual
jobs record but a budget-window batch's years don't), the set is those runs:
the total then runs from the gateway's submission, and ``queued`` is the
first stage. Otherwise the set is every run of the kind, the total is the
worker's time only, and there is no ``queued`` stage.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Literal

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    NonNegativeFloat,
    model_validator,
)

from policyengine_simulation_contract.installed_bundle import CountryId, NonEmptyText
from policyengine_simulation_contract.job_progress import JobExecution, JobStage

RUNTIME_ESTIMATES_DICT_NAME = "simulation-api-runtime-estimates"
RUNTIME_ESTIMATE_TABLE_KEY = "table"
# The fewest runs a duration's median and 90th percentile are given from.
MINIMUM_RUNS_PER_ESTIMATE = 20
# How far back the scheduled app reads: the central log keeps 30 days.
RUNTIME_ESTIMATE_WINDOW = timedelta(days=30)
# A reader treats an older table as missing: the app runs daily, so this is
# three missed runs.
RUNTIME_ESTIMATE_TABLE_MAXIMUM_AGE = timedelta(days=3)


class _EstimateModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class DurationEstimate(_EstimateModel):
    """The median and 90th percentile of one duration, in seconds, over its runs.

    The 90th percentile interpolates linearly between the two nearest runs.
    """

    median_seconds: NonNegativeFloat
    p90_seconds: NonNegativeFloat
    sample_count: int = Field(ge=MINIMUM_RUNS_PER_ESTIMATE)

    @model_validator(mode="after")
    def _percentile_not_below_median(self) -> DurationEstimate:
        if self.p90_seconds < self.median_seconds:
            msg = "the 90th percentile cannot be below the median"
            raise ValueError(msg)
        return self


class RuntimeEstimate(_EstimateModel):
    """Typical durations of one kind of run, or of one country and run type.

    ``region_type`` None means every region type of the country. ``total``
    is the whole run; ``stages`` has each stage measured in at least
    ``MINIMUM_RUNS_PER_ESTIMATE`` of the same runs.
    """

    country: CountryId
    region_type: NonEmptyText | None
    run_type: JobExecution
    includes_queue_time: bool
    total: DurationEstimate
    stages: dict[JobStage, DurationEstimate]

    @model_validator(mode="after")
    def _stages_from_the_same_runs(self) -> RuntimeEstimate:
        if (JobStage.QUEUED in self.stages) != self.includes_queue_time:
            msg = "a queued stage is given exactly when the total includes queue time"
            raise ValueError(msg)
        if any(
            stage.sample_count > self.total.sample_count
            for stage in self.stages.values()
        ):
            msg = "a stage cannot be measured in more runs than the total"
            raise ValueError(msg)
        return self

    def kind(self) -> tuple[str, str | None, JobExecution]:
        """Return what identifies the estimate: country, region type, run type."""
        return (self.country, self.region_type, self.run_type)


class RuntimeEstimateTable(_EstimateModel):
    """Every runtime estimate computed by one scheduled run, and its window."""

    schema_version: Literal[1] = 1
    computed_at: AwareDatetime
    window_start: AwareDatetime
    window_end: AwareDatetime
    estimates: tuple[RuntimeEstimate, ...]

    @model_validator(mode="after")
    def _one_estimate_per_kind(self) -> RuntimeEstimateTable:
        if self.window_end <= self.window_start:
            msg = "the window must end after it starts"
            raise ValueError(msg)
        kinds = [estimate.kind() for estimate in self.estimates]
        if len(kinds) != len(set(kinds)):
            msg = "the table has two estimates for one kind of run"
            raise ValueError(msg)
        return self

    def estimate_for(
        self,
        *,
        country: str,
        region_type: str | None,
        run_type: JobExecution,
    ) -> RuntimeEstimate | None:
        """Return the kind's estimate, else its country's, else None.

        A region type without an estimate of its own had fewer runs than the
        minimum, or none. A ``region_type`` of None, for a region with no
        known type, gets the country's estimate.
        """
        by_kind = {estimate.kind(): estimate for estimate in self.estimates}
        if region_type is not None:
            own = by_kind.get((country, region_type, run_type))
            if own is not None:
                return own
        return by_kind.get((country, None, run_type))

    def is_current(self, *, now: datetime) -> bool:
        """Return whether the table is recent enough to use at ``now``."""
        return now - self.computed_at <= RUNTIME_ESTIMATE_TABLE_MAXIMUM_AGE
