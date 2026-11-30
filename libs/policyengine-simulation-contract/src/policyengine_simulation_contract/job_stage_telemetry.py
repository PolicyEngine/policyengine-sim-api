"""The attribute each job stage's duration is recorded under.

``run_simulation`` sets one ``job_stage_seconds_<name>`` attribute for each
ended stage on its operation record, and the scheduled runtime estimates app
reads them back. The observability library drops every attribute whose key
contains "reform" (among other words), so the reform stage is recorded as
``job_stage_seconds_policy_change``; every other stage under its own value.
"""

from __future__ import annotations

from types import MappingProxyType

from policyengine_simulation_contract.job_progress import JobStage

_RECORDED_STAGE_NAMES = MappingProxyType({JobStage.REFORM: "policy_change"})


def job_stage_seconds_attribute(stage: JobStage) -> str:
    """Return the attribute that records ``stage``'s duration in seconds."""
    return f"job_stage_seconds_{_RECORDED_STAGE_NAMES.get(stage, stage.value)}"
