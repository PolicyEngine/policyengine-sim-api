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

from .partition import (
    country_has_segment_parts,
    region_type_of_segment_code,
    segment_dataset_kind,
    segment_region_groups,
    segment_region_types,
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
        """Reject repeated region codes."""
        if len(value) != len(set(value)):
            msg = "segment region codes must be unique"
            raise ValueError(msg)
        return value

    @model_validator(mode="after")
    def require_a_part_of_the_simulations_country(self) -> SegmentInput:
        """Accept a simulation of any role whose country and dataset kind have parts.

        A report's baseline or reform, or a simulation run started on its
        own, is split in the same way. Each region code must be of a type the
        country's parts on that dataset may hold (``SEGMENT_REGION_TYPE``).
        A country with no parts is refused before its dataset kind is read,
        since for a UK simulation that reads the installed bundle.
        """
        country = self.simulation.geography.country
        if not country_has_segment_parts(country):
            msg = f"API v2 has no parts for {country!r} simulations"
            raise ValueError(msg)
        dataset_kind = segment_dataset_kind(self.simulation)
        region_types = segment_region_types(country, dataset_kind)
        if segment_region_groups(country, dataset_kind) is None or region_types is None:
            msg = (
                f"API v2 has no parts for {country!r} simulations "
                f"on the {dataset_kind} dataset"
            )
            raise ValueError(msg)
        allowed_types, _ = region_types
        if any(
            region_type_of_segment_code(code) not in allowed_types
            for code in self.region_codes
        ):
            msg = (
                "segment region codes must identify "
                f"{' or '.join(allowed_types)} regions"
            )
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
