"""Independent Stage 12 simulation execution and report coordination."""

import logging

from .aggregation import (
    RetainedSimulationOutput,
    build_aggregate_report,
    build_spm_result,
)
from .budget_window_scheduling import coordinate_window_year
from .coordination import (
    CoordinatorDependencies,
    CoordinatorInvocation,
    coordinate_report,
)
from .failures import (
    Stage12CancellationError,
    Stage12ExecutionError,
    Stage12FailureDetail,
    Stage12InputError,
    redacted_failure_detail,
    validate_policy_periods,
)
from .fanout import (
    SegmentRunnerSeams,
    Stage12SegmentRunner,
    run_segmented_simulation,
)
from .household_job_recording import run_household_job
from .household_report_recording import run_household_report
from .household_run_calculation_recording import run_household_run_calculation
from .operation_records import (
    operation_record_attributes,
    report_record_attributes,
    report_run_named_by,
    row_id_or_none,
    simulation_run_named_by,
    simulation_worker_record_attributes,
)
from .partition import (
    should_segment_simulation,
    stage12_region_groups,
    stage12_region_groups_for_model,
)
from .segment_contracts import Stage12SegmentInput, Stage12SegmentResult
from .segmentation import (
    build_segment_inputs,
    calculate_segment,
    merge_segment_results,
)
from .simulation import (
    SimulationCalculation,
    SimulationWorkerDependencies,
    build_stage12_simulation,
    calculate_simulation_frames,
    run_single_simulation,
    simulation_input_sha256,
)

# Retain the existing internal import used by the focused runtime tests while
# locating the implementation with the rest of the aggregation logic.
_build_spm_result = build_spm_result

# The root logger stays at WARNING in a worker container, which would discard
# this package's INFO records before the observability runtime's handler sees
# them. Only Stage 12 processes import this package; the v1 code does not.
logging.getLogger(__name__).setLevel(logging.INFO)

__all__ = [
    "CoordinatorDependencies",
    "CoordinatorInvocation",
    "RetainedSimulationOutput",
    "SegmentRunnerSeams",
    "SimulationCalculation",
    "SimulationWorkerDependencies",
    "Stage12CancellationError",
    "Stage12ExecutionError",
    "Stage12FailureDetail",
    "Stage12InputError",
    "Stage12SegmentInput",
    "Stage12SegmentResult",
    "Stage12SegmentRunner",
    "build_aggregate_report",
    "build_segment_inputs",
    "build_stage12_simulation",
    "calculate_segment",
    "calculate_simulation_frames",
    "coordinate_report",
    "coordinate_window_year",
    "merge_segment_results",
    "operation_record_attributes",
    "redacted_failure_detail",
    "report_record_attributes",
    "report_run_named_by",
    "row_id_or_none",
    "run_household_job",
    "run_household_report",
    "run_household_run_calculation",
    "run_segmented_simulation",
    "run_single_simulation",
    "should_segment_simulation",
    "simulation_input_sha256",
    "simulation_run_named_by",
    "simulation_worker_record_attributes",
    "stage12_region_groups",
    "stage12_region_groups_for_model",
    "validate_policy_periods",
]
