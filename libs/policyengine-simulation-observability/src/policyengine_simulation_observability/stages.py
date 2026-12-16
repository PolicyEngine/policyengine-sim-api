"""Canonical stage registry for every simulation execution configuration.

Runtime code imports the named registry entry for the configuration it is
executing.  This keeps trace span names and their expected order in one place
instead of distributing string literals across the gateway and workers.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping


class RunConfiguration(StrEnum):
    """Kind of simulation run; each has a fixed stage plan in ``RUN_STAGE_REGISTRY``."""

    ANNUAL_IMPACT = "annual_impact"
    BUDGET_WINDOW = "budget_window"
    SEGMENTED_NATIONAL = "segmented_national"
    STAGE12_SHADOW_REPORT = "v2_economy_shadow_report"
    STAGE12_CANONICAL_REPORT = "v2_economy_canonical_report"
    STAGE12_SIMULATION = "v2_economy_simulation"
    STAGE12_SEGMENT = "v2_economy_segment"
    V2_HOUSEHOLD = "v2_household"
    RUNTIME_ESTIMATES = "runtime_estimates"


class Stage(StrEnum):
    """Every traced stage of any run; each value is the span name."""

    ANNUAL_EXECUTION = "run_simulation"
    BUDGET_WINDOW_EXECUTION = "run_budget_window_batch"
    SEGMENTED_NATIONAL_EXECUTION = "run_simulation_segment"

    REQUEST_PARSE = "request_parse"
    ROUTE_RESOLUTION = "route_resolution"
    POLICYENGINE_BUNDLE = "policyengine_bundle"
    MODAL_FUNCTION_SPAWN = "modal_function_spawn"
    MODAL_DICT_READ = "modal_dict_read"
    MODAL_JOB_METADATA_WRITE = "modal_job_metadata_write"
    MODAL_JOB_STATUS_POLL = "modal_job_status_poll"

    CREDENTIAL_SETUP = "credential_setup"
    COUNTRY_MODULE_LOAD = "country_module_load"
    REGION_RESOLUTION = "region_resolution"
    DATASET_RESOLUTION = "dataset_resolution"
    DATASET_LOAD = "dataset_load"
    POLICY_NORMALIZATION = "policy_normalization"
    SIMULATION_BUILD = "simulation_build"
    CALCULATION = "calculation"
    RESPONSE_SERIALIZATION = "response_serialization"

    BUDGET_WINDOW_CONTEXT = "budget_window_context"
    BUDGET_WINDOW_STATE_LOAD = "budget_window_state_load"
    BUDGET_WINDOW_STATE_WRITE = "budget_window_state_write"
    BUDGET_WINDOW_CHILD_SPAWN = "budget_window_child_spawn"
    BUDGET_WINDOW_RESULT_PARSE = "budget_window_result_parse"
    BUDGET_WINDOW_AGGREGATION = "budget_window_aggregation"
    BUDGET_WINDOW_CHILD_REQUEST_BUILD = "budget_window_child_request_build"
    BUDGET_WINDOW_STATUS_SERIALIZATION = "budget_window_status_serialization"

    SEGMENTED_NATIONAL_CHILD_SPAWN = "segmented_national_child_spawn"
    SEGMENTED_NATIONAL_REDUCE = "segmented_national_reduce"
    MODAL_JOB_METADATA_READ = "modal_job_metadata_read"
    MODAL_JOB_PROGRESS_READ = "modal_job_progress_read"
    MODAL_RUNTIME_ESTIMATES_READ = "modal_runtime_estimates_read"

    SIMULATION_OUTPUT_BUILD = "simulation_output_build"
    SIMULATION_OUTPUT_MODEL_DUMP = "simulation_output_model_dump"
    ECONOMIC_IMPACT_ANALYSIS = "economic_impact_analysis"
    OUTPUT_BUDGETARY_IMPACT = "output_budgetary_impact"
    OUTPUT_DETAILED_BUDGET = "output_detailed_budget"
    OUTPUT_DECILE = "output_decile"
    OUTPUT_INEQUALITY = "output_inequality"
    OUTPUT_POVERTY = "output_poverty"
    OUTPUT_INTRA_DECILE = "output_intra_decile"
    OUTPUT_WEALTH_DECILE = "output_wealth_decile"
    OUTPUT_INTRA_WEALTH_DECILE = "output_intra_wealth_decile"
    OUTPUT_LABOR_SUPPLY = "output_labor_supply"
    OUTPUT_CONGRESSIONAL_DISTRICT = "output_congressional_district"
    OUTPUT_UK_CONSTITUENCY = "output_uk_constituency"
    OUTPUT_UK_LOCAL_AUTHORITY = "output_uk_local_authority"
    OUTPUT_CLIFF = "output_cliff"
    OUTPUT_MODEL_VERSION = "output_model_version"
    OUTPUT_DATA_VERSION = "output_data_version"

    STAGE12_ENTRY_DISPATCH = "v2_economy_entry_dispatch"
    STAGE12_COORDINATOR_EXECUTION = "v2_economy_coordinator_execution"
    STAGE12_COORDINATOR_CLAIM = "v2_economy_coordinator_claim"
    STAGE12_COORDINATOR_PREPARATION = "v2_economy_coordinator_preparation"
    STAGE12_OUTPUT_PLANNING = "v2_economy_output_planning"
    STAGE12_COUNTRY_MODEL_LOAD = "v2_economy_country_model_load"
    STAGE12_OUTPUT_CONFIGURATION = "v2_economy_output_configuration"
    STAGE12_OUTPUT_VARIABLE_RESOLUTION = "v2_economy_output_variable_resolution"
    STAGE12_CHILD_INPUT_PLANNING = "v2_economy_child_input_planning"
    STAGE12_CHILD_STATE_CREATE = "v2_economy_child_state_create"
    STAGE12_CHILD_DISPATCH = "v2_economy_child_dispatch"
    STAGE12_CHILD_WAIT = "v2_economy_child_wait"
    STAGE12_INPUT_WRITE = "v2_economy_input_write"
    STAGE12_SIMULATION_EXECUTION = "v2_economy_simulation_execution"
    STAGE12_SEGMENT_EXECUTION = "v2_economy_segment_execution"
    STAGE12_SEGMENT_DISPATCH = "v2_economy_segment_dispatch"
    STAGE12_SEGMENT_WAIT = "v2_economy_segment_wait"
    STAGE12_SEGMENT_MERGE = "v2_economy_segment_merge"
    STAGE12_CACHE_LOOKUP = "v2_economy_cache_lookup"
    STAGE12_CALCULATION = "v2_economy_calculation"
    STAGE12_SIMULATION_ARTIFACT_WRITE = "v2_economy_simulation_artifact_write"
    STAGE12_ARTIFACT_READ = "v2_economy_artifact_read"
    STAGE12_AGGREGATION = "v2_economy_aggregation"
    STAGE12_AGGREGATE_ARTIFACT_WRITE = "v2_economy_aggregate_artifact_write"
    STAGE12_RESULT_COMPARISON = "v2_economy_result_comparison"
    V2_HOUSEHOLD_EXECUTION = "v2_household_execution"
    V2_HOUSEHOLD_COUNTRY_MODEL_LOAD = "v2_household_country_model_load"
    V2_HOUSEHOLD_INPUT_NORMALIZATION = "v2_household_input_normalization"
    V2_HOUSEHOLD_CALCULATION = "v2_household_calculation"
    RUNTIME_ESTIMATES_COMPUTATION = "runtime_estimates_computation"


@dataclass(frozen=True)
class StagePlan:
    """Stages one run configuration may emit, in their expected order."""

    configuration: RunConfiguration
    stages: tuple[Stage, ...]

    def name(self, stage: Stage) -> str:
        """Return a configured stage name, rejecting unregistered use."""
        if stage not in self.stages:
            msg = f"{stage.value!r} is not registered for {self.configuration.value!r}"
            raise ValueError(msg)
        return stage.value


_COMMON_SIMULATION = (
    Stage.CREDENTIAL_SETUP,
    Stage.COUNTRY_MODULE_LOAD,
    Stage.REGION_RESOLUTION,
    Stage.DATASET_RESOLUTION,
    Stage.DATASET_LOAD,
    Stage.POLICY_NORMALIZATION,
    Stage.SIMULATION_BUILD,
    Stage.CALCULATION,
    Stage.SIMULATION_OUTPUT_BUILD,
    Stage.ECONOMIC_IMPACT_ANALYSIS,
    Stage.OUTPUT_MODEL_VERSION,
    Stage.OUTPUT_DATA_VERSION,
    Stage.OUTPUT_BUDGETARY_IMPACT,
    Stage.OUTPUT_DETAILED_BUDGET,
    Stage.OUTPUT_DECILE,
    Stage.OUTPUT_INEQUALITY,
    Stage.OUTPUT_POVERTY,
    Stage.OUTPUT_INTRA_DECILE,
    Stage.OUTPUT_WEALTH_DECILE,
    Stage.OUTPUT_INTRA_WEALTH_DECILE,
    Stage.OUTPUT_LABOR_SUPPLY,
    Stage.OUTPUT_CONGRESSIONAL_DISTRICT,
    Stage.OUTPUT_UK_CONSTITUENCY,
    Stage.OUTPUT_UK_LOCAL_AUTHORITY,
    Stage.OUTPUT_CLIFF,
    Stage.RESPONSE_SERIALIZATION,
    Stage.SIMULATION_OUTPUT_MODEL_DUMP,
)

_ANNUAL_IMPACT = (
    Stage.ANNUAL_EXECUTION,
    Stage.ROUTE_RESOLUTION,
    Stage.REQUEST_PARSE,
    Stage.POLICYENGINE_BUNDLE,
    Stage.MODAL_FUNCTION_SPAWN,
    Stage.MODAL_JOB_METADATA_WRITE,
    Stage.MODAL_JOB_METADATA_READ,
    Stage.MODAL_JOB_STATUS_POLL,
    Stage.MODAL_JOB_PROGRESS_READ,
    Stage.MODAL_RUNTIME_ESTIMATES_READ,
    Stage.MODAL_DICT_READ,
    *_COMMON_SIMULATION,
)

_BUDGET_WINDOW = (
    Stage.BUDGET_WINDOW_EXECUTION,
    Stage.ROUTE_RESOLUTION,
    Stage.POLICYENGINE_BUNDLE,
    Stage.REQUEST_PARSE,
    Stage.MODAL_FUNCTION_SPAWN,
    Stage.MODAL_JOB_METADATA_WRITE,
    Stage.BUDGET_WINDOW_CONTEXT,
    Stage.BUDGET_WINDOW_STATE_LOAD,
    Stage.BUDGET_WINDOW_STATE_WRITE,
    Stage.BUDGET_WINDOW_CHILD_REQUEST_BUILD,
    Stage.BUDGET_WINDOW_CHILD_SPAWN,
    Stage.BUDGET_WINDOW_RESULT_PARSE,
    Stage.BUDGET_WINDOW_AGGREGATION,
    Stage.BUDGET_WINDOW_STATUS_SERIALIZATION,
    Stage.MODAL_JOB_STATUS_POLL,
    *_COMMON_SIMULATION,
)

_SEGMENTED_NATIONAL = (
    Stage.SEGMENTED_NATIONAL_EXECUTION,
    Stage.REQUEST_PARSE,
    Stage.SEGMENTED_NATIONAL_CHILD_SPAWN,
    Stage.MODAL_JOB_STATUS_POLL,
    Stage.SEGMENTED_NATIONAL_REDUCE,
    *_COMMON_SIMULATION,
)

_STAGE12_COMMON = (
    Stage.STAGE12_ENTRY_DISPATCH,
    Stage.STAGE12_COORDINATOR_EXECUTION,
    Stage.STAGE12_COORDINATOR_CLAIM,
    Stage.STAGE12_COORDINATOR_PREPARATION,
    Stage.STAGE12_OUTPUT_PLANNING,
    Stage.STAGE12_COUNTRY_MODEL_LOAD,
    Stage.STAGE12_OUTPUT_CONFIGURATION,
    Stage.STAGE12_OUTPUT_VARIABLE_RESOLUTION,
    Stage.STAGE12_CHILD_INPUT_PLANNING,
    Stage.STAGE12_CHILD_STATE_CREATE,
    Stage.STAGE12_CHILD_DISPATCH,
    Stage.STAGE12_CHILD_WAIT,
    Stage.STAGE12_ARTIFACT_READ,
    Stage.STAGE12_AGGREGATION,
    Stage.STAGE12_AGGREGATE_ARTIFACT_WRITE,
)

RUN_STAGE_REGISTRY: Mapping[RunConfiguration, StagePlan] = MappingProxyType(
    {
        RunConfiguration.ANNUAL_IMPACT: StagePlan(
            RunConfiguration.ANNUAL_IMPACT, _ANNUAL_IMPACT
        ),
        RunConfiguration.BUDGET_WINDOW: StagePlan(
            RunConfiguration.BUDGET_WINDOW, _BUDGET_WINDOW
        ),
        RunConfiguration.SEGMENTED_NATIONAL: StagePlan(
            RunConfiguration.SEGMENTED_NATIONAL, _SEGMENTED_NATIONAL
        ),
        RunConfiguration.STAGE12_SHADOW_REPORT: StagePlan(
            RunConfiguration.STAGE12_SHADOW_REPORT,
            (*_STAGE12_COMMON, Stage.STAGE12_RESULT_COMPARISON),
        ),
        RunConfiguration.STAGE12_CANONICAL_REPORT: StagePlan(
            RunConfiguration.STAGE12_CANONICAL_REPORT, _STAGE12_COMMON
        ),
        RunConfiguration.STAGE12_SIMULATION: StagePlan(
            RunConfiguration.STAGE12_SIMULATION,
            (
                Stage.STAGE12_SIMULATION_EXECUTION,
                Stage.STAGE12_INPUT_WRITE,
                Stage.STAGE12_SEGMENT_DISPATCH,
                Stage.STAGE12_SEGMENT_WAIT,
                Stage.STAGE12_SEGMENT_MERGE,
                Stage.CREDENTIAL_SETUP,
                Stage.COUNTRY_MODULE_LOAD,
                Stage.REGION_RESOLUTION,
                Stage.DATASET_RESOLUTION,
                Stage.DATASET_LOAD,
                Stage.POLICY_NORMALIZATION,
                Stage.SIMULATION_BUILD,
                Stage.STAGE12_CACHE_LOOKUP,
                Stage.STAGE12_CALCULATION,
                Stage.STAGE12_SIMULATION_ARTIFACT_WRITE,
            ),
        ),
        RunConfiguration.STAGE12_SEGMENT: StagePlan(
            RunConfiguration.STAGE12_SEGMENT,
            (
                Stage.STAGE12_SEGMENT_EXECUTION,
                Stage.CREDENTIAL_SETUP,
                Stage.COUNTRY_MODULE_LOAD,
                Stage.REGION_RESOLUTION,
                Stage.DATASET_RESOLUTION,
                Stage.DATASET_LOAD,
                Stage.POLICY_NORMALIZATION,
                Stage.SIMULATION_BUILD,
                Stage.STAGE12_CACHE_LOOKUP,
                Stage.STAGE12_CALCULATION,
            ),
        ),
        # One v2 household function call: loading the country model,
        # preparing the household, then calculating it under its policy.
        RunConfiguration.V2_HOUSEHOLD: StagePlan(
            RunConfiguration.V2_HOUSEHOLD,
            (
                Stage.V2_HOUSEHOLD_EXECUTION,
                Stage.V2_HOUSEHOLD_COUNTRY_MODEL_LOAD,
                Stage.V2_HOUSEHOLD_INPUT_NORMALIZATION,
                Stage.V2_HOUSEHOLD_CALCULATION,
            ),
        ),
        # One scheduled run of the runtime estimates app: reading production
        # run records, computing the table and storing it.
        RunConfiguration.RUNTIME_ESTIMATES: StagePlan(
            RunConfiguration.RUNTIME_ESTIMATES,
            (Stage.RUNTIME_ESTIMATES_COMPUTATION,),
        ),
    }
)

ANNUAL_IMPACT_STAGES = RUN_STAGE_REGISTRY[RunConfiguration.ANNUAL_IMPACT]
BUDGET_WINDOW_STAGES = RUN_STAGE_REGISTRY[RunConfiguration.BUDGET_WINDOW]
SEGMENTED_NATIONAL_STAGES = RUN_STAGE_REGISTRY[RunConfiguration.SEGMENTED_NATIONAL]
STAGE12_SHADOW_REPORT_STAGES = RUN_STAGE_REGISTRY[
    RunConfiguration.STAGE12_SHADOW_REPORT
]
STAGE12_CANONICAL_REPORT_STAGES = RUN_STAGE_REGISTRY[
    RunConfiguration.STAGE12_CANONICAL_REPORT
]
STAGE12_SIMULATION_STAGES = RUN_STAGE_REGISTRY[RunConfiguration.STAGE12_SIMULATION]
STAGE12_SEGMENT_STAGES = RUN_STAGE_REGISTRY[RunConfiguration.STAGE12_SEGMENT]
V2_HOUSEHOLD_STAGES = RUN_STAGE_REGISTRY[RunConfiguration.V2_HOUSEHOLD]
RUNTIME_ESTIMATES_STAGES = RUN_STAGE_REGISTRY[RunConfiguration.RUNTIME_ESTIMATES]
