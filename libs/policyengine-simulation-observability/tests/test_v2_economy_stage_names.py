"""Pins of the operation and span names API v2's economy functions log."""

from policyengine_simulation_observability.stages import (
    RUN_STAGE_REGISTRY,
    RunConfiguration,
)

# The steps of a report's coordinator, in the order they run.
REPORT_STAGE_NAMES = [
    "v2_economy_entry_dispatch",
    "v2_economy_coordinator_execution",
    "v2_economy_coordinator_claim",
    "v2_economy_coordinator_preparation",
    "v2_economy_output_planning",
    "v2_economy_country_model_load",
    "v2_economy_output_configuration",
    "v2_economy_output_variable_resolution",
    "v2_economy_child_input_planning",
    "v2_economy_child_state_create",
    "v2_economy_child_dispatch",
    "v2_economy_child_wait",
    "v2_economy_artifact_read",
    "v2_economy_aggregation",
    "v2_economy_aggregate_artifact_write",
]


def _stage_names(configuration: str) -> list[str]:
    return [
        stage.value
        for stage in RUN_STAGE_REGISTRY[RunConfiguration(configuration)].stages
    ]


def test_a_reports_coordinator_logs_v2_economy_names() -> None:
    assert _stage_names("v2_economy_canonical_report") == REPORT_STAGE_NAMES


def test_a_simulation_worker_logs_v2_economy_names() -> None:
    assert _stage_names("v2_economy_simulation") == [
        "v2_economy_simulation_execution",
        "v2_economy_input_write",
        "v2_economy_segment_dispatch",
        "v2_economy_segment_wait",
        "v2_economy_segment_merge",
        "credential_setup",
        "country_module_load",
        "region_resolution",
        "dataset_resolution",
        "dataset_load",
        "policy_normalization",
        "simulation_build",
        "v2_economy_cache_lookup",
        "v2_economy_calculation",
        "v2_economy_simulation_artifact_write",
    ]


def test_a_region_group_worker_logs_v2_economy_names() -> None:
    assert _stage_names("v2_economy_segment") == [
        "v2_economy_segment_execution",
        "credential_setup",
        "country_module_load",
        "region_resolution",
        "dataset_resolution",
        "dataset_load",
        "policy_normalization",
        "simulation_build",
        "v2_economy_cache_lookup",
        "v2_economy_calculation",
    ]
