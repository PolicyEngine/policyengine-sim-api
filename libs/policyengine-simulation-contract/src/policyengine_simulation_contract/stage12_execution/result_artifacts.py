"""The stored simulation outputs and aggregate results of an API v2 report."""

from __future__ import annotations

from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, JsonValue, field_validator, model_validator

from policyengine_simulation_contract.spm import SPMComparisonProvenance, SPMProvenance

# Models subclass these bases through the package's path, which ruff.toml
# lists as runtime-evaluated; base.py binds them in the package first.
from policyengine_simulation_contract.stage12_execution import StrictContractModel
from policyengine_simulation_contract.stage12_execution.base import (
    ArtifactReference,
    BundleProvenance,
    ContractText,
    Sha256Digest,
    SimulationRole,
)
from policyengine_simulation_contract.stage12_execution.report_inputs import (
    ReportAggregate,
)


class RowIdentity(StrictContractModel):
    """Fingerprint of the rows in a simulation artifact.

    Names the identifier columns and gives the row count and a SHA-256 over the
    row identifiers, so artifacts can be checked to cover the same rows.
    """

    schema_version: Literal[1] = 1
    identifier_columns: Annotated[tuple[ContractText, ...], Field(min_length=1)]
    row_count: Annotated[int, Field(ge=0)]
    identity_sha256: Sha256Digest

    @field_validator("identifier_columns")
    @classmethod
    def require_unique_columns(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        """Reject repeated identifier column names."""
        if len(value) != len(set(value)):
            msg = "row identifier columns must be unique"
            raise ValueError(msg)
        return value


class SimulationArtifactDescriptor(StrictContractModel):
    """The stored output of one simulation of a report.

    Points to the artifact and records the digest of the output plan it follows,
    its row identity, its bundle provenance and, for SPM calculations, the
    calculation receipt.
    """

    contract_version: Literal[1] = 1
    evaluation_id: UUID
    simulation_execution_id: UUID
    role: SimulationRole
    artifact: ArtifactReference
    output_schema_version: Literal[1] = 1
    output_plan_sha256: Sha256Digest
    row_identity: RowIdentity
    bundle: BundleProvenance
    calculation_provenance: SPMProvenance | None = None


class AggregateReportArtifactPayload(StrictContractModel):
    """Complete JSON payload stored in one aggregate report artifact."""

    contract_version: Literal[1] = 1
    aggregate_schema_version: Literal[1] = 1
    evaluation_id: UUID
    requested_aggregates: Annotated[tuple[ReportAggregate, ...], Field(min_length=1)]
    bundle: BundleProvenance
    result: dict[str, JsonValue]

    @field_validator("requested_aggregates")
    @classmethod
    def require_unique_aggregates(
        cls,
        value: tuple[ReportAggregate, ...],
    ) -> tuple[ReportAggregate, ...]:
        """Reject repeated aggregate names."""
        if len(value) != len(set(value)):
            msg = "requested aggregates must be unique"
            raise ValueError(msg)
        return value

    @model_validator(mode="after")
    def validate_spm_provenance(self) -> AggregateReportArtifactPayload:
        """Reject duplicate or noncanonical SPM data in aggregate artifacts."""
        if "spm_config" in self.result:
            msg = "aggregate result must not include legacy spm_config"
            raise ValueError(msg)
        # Reports without US SPM calculations serialize this optional field
        # as null. Validate a supplied record, not the absence of one.
        provenance = self.result.get("spm_provenance")
        if provenance is not None:
            SPMComparisonProvenance.model_validate(provenance)
        return self
