"""Versioned Stage 12 report, simulation, and artifact contracts.

The contracts live in this package's modules, and this module re-exports
them. base.py comes first: the other modules subclass its models through
this package's path.
"""

from policyengine_simulation_contract.stage12_execution.base import (
    SIMULATION_PARQUET_PAYLOAD_CONTRACT,
    ArtifactMediaType,
    ArtifactReference,
    BundleProvenance,
    ContractText,
    CountryId,
    DatasetArtifactMediaType,
    DatasetArtifactReference,
    DatasetArtifactUri,
    DatasetPopulationInput,
    DatasetProvenance,
    GeographySelection,
    HouseholdPopulationInput,
    ObservabilityId,
    PopulationInput,
    Sha256Digest,
    SimulationExecutionInput,
    SimulationParquetPayloadContract,
    SimulationRole,
    StorageUri,
    StrictContractModel,
)
from policyengine_simulation_contract.stage12_execution.budget_window_years import (
    report_run_artifact_prefix,
    require_artifact_environment,
    year_calculation,
)
from policyengine_simulation_contract.stage12_execution.comparison_runs import (
    MAX_COMPARISON_RUN_ARTIFACT_RETENTION,
    ErrorCode,
    ErrorSummary,
    ReportRunIds,
    Stage12InvocationContext,
)
from policyengine_simulation_contract.stage12_execution.report_inputs import (
    EntityOutputPlan,
    PlannedSimulationExecutionInput,
    ReportAggregate,
    ReportExecutionInput,
    ReportOutputRequirements,
    Stage12OutputPlan,
    stage12_output_plan_sha256,
)
from policyengine_simulation_contract.stage12_execution.result_artifacts import (
    AggregateReportArtifactPayload,
    RowIdentity,
    SimulationArtifactDescriptor,
)
from policyengine_simulation_contract.uk_geography import (
    UKLocalAuthorityBoundaryVersion,
    UKLocalAuthorityMetadata,
)

__all__ = [
    "MAX_COMPARISON_RUN_ARTIFACT_RETENTION",
    "SIMULATION_PARQUET_PAYLOAD_CONTRACT",
    "AggregateReportArtifactPayload",
    "ArtifactMediaType",
    "ArtifactReference",
    "BundleProvenance",
    "ContractText",
    "CountryId",
    "DatasetArtifactMediaType",
    "DatasetArtifactReference",
    "DatasetArtifactUri",
    "DatasetPopulationInput",
    "DatasetProvenance",
    "EntityOutputPlan",
    "ErrorCode",
    "ErrorSummary",
    "GeographySelection",
    "HouseholdPopulationInput",
    "ObservabilityId",
    "PlannedSimulationExecutionInput",
    "PopulationInput",
    "ReportAggregate",
    "ReportExecutionInput",
    "ReportOutputRequirements",
    "ReportRunIds",
    "RowIdentity",
    "Sha256Digest",
    "SimulationArtifactDescriptor",
    "SimulationExecutionInput",
    "SimulationParquetPayloadContract",
    "SimulationRole",
    "Stage12InvocationContext",
    "Stage12OutputPlan",
    "StorageUri",
    "StrictContractModel",
    "UKLocalAuthorityBoundaryVersion",
    "UKLocalAuthorityMetadata",
    "report_run_artifact_prefix",
    "require_artifact_environment",
    "stage12_output_plan_sha256",
    "year_calculation",
]
