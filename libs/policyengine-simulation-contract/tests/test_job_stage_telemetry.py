"""The attribute each job stage's duration is recorded under."""

from __future__ import annotations

from policyengine_simulation_contract.job_progress import JobStage
from policyengine_simulation_contract.job_stage_telemetry import (
    job_stage_seconds_attribute,
)


def test_the_reform_stage_is_recorded_under_a_name_the_log_keeps() -> None:
    """The observability library drops every key that contains "reform"."""
    assert (
        job_stage_seconds_attribute(JobStage.REFORM)
        == "job_stage_seconds_policy_change"
    )


def test_every_other_stage_is_recorded_under_its_own_name() -> None:
    for stage in JobStage:
        if stage is not JobStage.REFORM:
            assert job_stage_seconds_attribute(stage) == (
                f"job_stage_seconds_{stage.value}"
            )
