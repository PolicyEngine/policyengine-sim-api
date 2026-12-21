"""Strict internal contracts for API v2 segment function calls."""

from __future__ import annotations

from hashlib import sha256
from typing import Annotated, Literal

from policyengine_simulation_contract.run_contracts import (
    PlannedSimulationExecutionInput,
    Sha256Digest,
    SimulationRole,
)
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from policyengine_simulation_executor.prebuilt_cache.partition import (
    MAX_SEGMENT_COUNT,
)


class _StrictSegmentModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class SegmentInput(_StrictSegmentModel):
    """One single-policy region-group calculation."""

    schema_version: Literal[1] = 1
    simulation: PlannedSimulationExecutionInput
    segment_index: Annotated[int, Field(ge=0, lt=MAX_SEGMENT_COUNT)]
    region_codes: Annotated[tuple[str, ...], Field(min_length=1)]

    @field_validator("region_codes")
    @classmethod
    def require_unique_region_codes(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        """Reject repeated region codes and codes that are not US states."""
        if len(value) != len(set(value)):
            msg = "segment region codes must be unique"
            raise ValueError(msg)
        if any(not code.startswith("state/") for code in value):
            msg = "segment region codes must identify state regions"
            raise ValueError(msg)
        return value

    @model_validator(mode="after")
    def require_us_simulation(self) -> SegmentInput:
        """Accept only US simulations, of any role.

        A report's baseline or reform, or a simulation run started on its
        own, is segmented in the same way.
        """
        if self.simulation.geography.country != "us":
            msg = "API v2 segments currently support only the US"
            raise ValueError(msg)
        return self


class SegmentResult(_StrictSegmentModel):
    """Compressed, dtype-preserving output from one segment calculation."""

    schema_version: Literal[1] = 1
    segment_index: Annotated[int, Field(ge=0, lt=MAX_SEGMENT_COUNT)]
    role: SimulationRole
    region_codes: Annotated[tuple[str, ...], Field(min_length=1)]
    parquet_payload: Annotated[bytes, Field(min_length=1)]
    payload_sha256: Sha256Digest

    @field_validator("region_codes")
    @classmethod
    def require_unique_region_codes(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        """Reject repeated region codes."""
        if len(value) != len(set(value)):
            msg = "segment region codes must be unique"
            raise ValueError(msg)
        return value

    @model_validator(mode="after")
    def require_payload_digest(self) -> SegmentResult:
        """Require ``payload_sha256`` to be the SHA-256 of the payload bytes."""
        if sha256(self.parquet_payload).hexdigest() != self.payload_sha256:
            msg = "segment payload digest differs from its bytes"
            raise ValueError(msg)
        return self
