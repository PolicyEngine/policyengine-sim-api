import pytest
from policyengine_simulation_observability.stages import (
    RUN_STAGE_REGISTRY,
    RunConfiguration,
    Stage,
)


def test_registry_defines_every_run_configuration_and_stage() -> None:
    assert set(RUN_STAGE_REGISTRY) == set(RunConfiguration)
    registered = {
        stage
        for stage_plan in RUN_STAGE_REGISTRY.values()
        for stage in stage_plan.stages
    }
    assert registered == set(Stage)


@pytest.mark.parametrize("stage_plan", RUN_STAGE_REGISTRY.values())
def test_each_stage_plan_is_ordered_and_contains_no_duplicates(stage_plan) -> None:
    assert stage_plan.stages
    assert len(stage_plan.stages) == len(set(stage_plan.stages))
    assert all(stage_plan.name(stage) == stage.value for stage in stage_plan.stages)


def test_stage_plan_rejects_a_stage_from_another_configuration() -> None:
    annual = RUN_STAGE_REGISTRY[RunConfiguration.ANNUAL_IMPACT]

    with pytest.raises(ValueError, match="not registered"):
        annual.name(Stage.STAGE12_AGGREGATION)


def test_the_report_plan_includes_output_planning_breakdown() -> None:
    stages = RUN_STAGE_REGISTRY[RunConfiguration.STAGE12_CANONICAL_REPORT].stages

    assert Stage.STAGE12_COORDINATOR_PREPARATION in stages
    assert Stage.STAGE12_OUTPUT_PLANNING in stages
    assert Stage.STAGE12_COUNTRY_MODEL_LOAD in stages
    assert Stage.STAGE12_OUTPUT_CONFIGURATION in stages
    assert Stage.STAGE12_OUTPUT_VARIABLE_RESOLUTION in stages
    assert Stage.STAGE12_CHILD_INPUT_PLANNING in stages


def test_no_plan_names_the_comparisons_stages() -> None:
    """The comparison's own steps are gone with it (E7 · 1)."""
    configurations = {configuration.value for configuration in RunConfiguration}
    stage_names = {stage.value for stage in Stage}

    assert "stage12_shadow_report" not in configurations
    assert stage_names.isdisjoint(
        {
            "stage12_entry_dispatch",
            "stage12_child_state_create",
            "stage12_aggregate_artifact_write",
            "stage12_result_comparison",
        }
    )


def test_the_report_plan_lists_the_report_runs_steps_in_order() -> None:
    report = RUN_STAGE_REGISTRY[RunConfiguration.STAGE12_CANONICAL_REPORT]

    assert report.stages == (
        Stage.STAGE12_COORDINATOR_EXECUTION,
        Stage.STAGE12_COORDINATOR_CLAIM,
        Stage.STAGE12_COORDINATOR_PREPARATION,
        Stage.STAGE12_OUTPUT_PLANNING,
        Stage.STAGE12_COUNTRY_MODEL_LOAD,
        Stage.STAGE12_OUTPUT_CONFIGURATION,
        Stage.STAGE12_OUTPUT_VARIABLE_RESOLUTION,
        Stage.STAGE12_CHILD_INPUT_PLANNING,
        Stage.STAGE12_CHILD_DISPATCH,
        Stage.STAGE12_CHILD_WAIT,
        Stage.STAGE12_ARTIFACT_READ,
        Stage.STAGE12_AGGREGATION,
    )


def test_annual_status_polls_measure_the_job_progress_read() -> None:
    annual = RUN_STAGE_REGISTRY[RunConfiguration.ANNUAL_IMPACT]

    assert annual.name(Stage.MODAL_JOB_PROGRESS_READ) == "modal_job_progress_read"


def test_annual_submissions_measure_the_runtime_estimates_read() -> None:
    annual = RUN_STAGE_REGISTRY[RunConfiguration.ANNUAL_IMPACT]

    assert (
        annual.name(Stage.MODAL_RUNTIME_ESTIMATES_READ)
        == "modal_runtime_estimates_read"
    )


def test_v2_household_plan_measures_model_load_inputs_and_each_policy() -> None:
    household = RUN_STAGE_REGISTRY[RunConfiguration.V2_HOUSEHOLD]

    assert household.stages == (
        Stage.V2_HOUSEHOLD_EXECUTION,
        Stage.V2_HOUSEHOLD_COUNTRY_MODEL_LOAD,
        Stage.V2_HOUSEHOLD_INPUT_NORMALIZATION,
        Stage.V2_HOUSEHOLD_CALCULATION,
    )
    assert household.name(Stage.V2_HOUSEHOLD_CALCULATION) == "v2_household_calculation"


def test_runtime_estimates_plan_names_its_one_operation() -> None:
    """The scheduled estimates app records one operation per run, nothing nested."""
    estimates = RUN_STAGE_REGISTRY[RunConfiguration.RUNTIME_ESTIMATES]

    assert estimates.stages == (Stage.RUNTIME_ESTIMATES_COMPUTATION,)
    assert (
        estimates.name(Stage.RUNTIME_ESTIMATES_COMPUTATION)
        == "runtime_estimates_computation"
    )
