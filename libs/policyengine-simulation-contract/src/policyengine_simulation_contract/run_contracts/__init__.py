"""Versioned API v2 report, simulation, and artifact contracts.

The contracts live in this package's modules, and this module re-exports
them. base.py comes first: the other modules subclass its models through
this package's path.
"""

from policyengine_simulation_contract.run_contracts.base import (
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
    PopulationInput,
    Sha256Digest,
    SimulationExecutionInput,
    SimulationParquetPayloadContract,
    SimulationRole,
    StorageUri,
    StrictContractModel,
)
from policyengine_simulation_contract.run_contracts.budget_window_years import (
    report_run_artifact_prefix,
    require_artifact_environment,
    year_calculation,
)
from policyengine_simulation_contract.run_contracts.report_inputs import (
    EntityOutputPlan,
    OutputPlan,
    PlannedSimulationExecutionInput,
    ReportAggregate,
    ReportExecutionInput,
    ReportOutputRequirements,
    compute_output_plan_sha256,
)
from policyengine_simulation_contract.run_contracts.result_artifacts import (
    AggregateReportArtifactPayload,
    RowIdentity,
    SimulationArtifactDescriptor,
)
from policyengine_simulation_contract.run_contracts.run_call_context import (
    MAX_COMPARISON_RUN_ARTIFACT_RETENTION,
    ErrorSummary,
    ReportRunIds,
    RunCallContext,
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
    "ErrorSummary",
    "GeographySelection",
    "HouseholdPopulationInput",
    "OutputPlan",
    "PlannedSimulationExecutionInput",
    "PopulationInput",
    "ReportAggregate",
    "ReportExecutionInput",
    "ReportOutputRequirements",
    "ReportRunIds",
    "RowIdentity",
    "RunCallContext",
    "Sha256Digest",
    "SimulationArtifactDescriptor",
    "SimulationExecutionInput",
    "SimulationParquetPayloadContract",
    "SimulationRole",
    "StorageUri",
    "StrictContractModel",
    "UKLocalAuthorityBoundaryVersion",
    "UKLocalAuthorityMetadata",
    "compute_output_plan_sha256",
    "report_run_artifact_prefix",
    "require_artifact_environment",
    "year_calculation",
]
