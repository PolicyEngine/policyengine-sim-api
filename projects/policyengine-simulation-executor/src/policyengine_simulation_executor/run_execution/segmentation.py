"""Independent API v2 segment calculation and exact national merge."""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from typing import TYPE_CHECKING

import pandas as pd
from policyengine_simulation_observability.stages import V2_SEGMENT_STAGES
from policyengine_simulation_output_files import deserialize_simulation_frames

from policyengine_simulation_executor.run_files import (
    deserialize_calculation_provenance,
    deserialize_uk_local_authority_metadata,
    serialize_simulation_frames,
)

from .output_planning import segment_part_output_plan, validate_output_frames
from .partition import (
    country_has_segment_parts,
    segment_dataset_kind,
    segment_region_groups,
)
from .segment_contracts import SegmentInput, SegmentResult
from .simulation import SimulationCalculation, calculate_simulation_frames

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from policyengine_observability import ObservabilityRuntime
    from policyengine_simulation_contract.run_contracts import (
        PlannedSimulationExecutionInput,
    )
    from policyengine_simulation_contract.spm import SPMProvenance
    from policyengine_simulation_contract.uk_geography import (
        UKLocalAuthorityMetadata,
    )


def build_segment_inputs(
    simulation: PlannedSimulationExecutionInput,
    *,
    groups: Sequence[Sequence[str]] | None = None,
) -> tuple[SegmentInput, ...]:
    """Build one immutable single-policy input per region group.

    ``groups`` replaces the run's parts, read by its country and dataset kind,
    and must hold as many groups as they do. A country with no parts is
    refused before its dataset kind is read, since for a UK simulation that
    reads the installed bundle.
    """
    country = simulation.geography.country
    run_groups = (
        segment_region_groups(country, segment_dataset_kind(simulation))
        if country_has_segment_parts(country)
        else None
    )
    selected = groups or run_groups
    if not selected or run_groups is None:
        msg = "API v2 simulation has no national partition"
        raise ValueError(msg)
    if len(selected) != len(run_groups):
        msg = f"API v2 national partition must contain {len(run_groups)} groups"
        raise ValueError(msg)
    return tuple(
        SegmentInput(
            simulation=simulation,
            segment_index=index,
            region_codes=tuple(group),
        )
        for index, group in enumerate(selected)
    )


def _scoped_simulation(segment: SegmentInput) -> PlannedSimulationExecutionInput:
    """Return the segment's simulation: its region group, and the part output plan.

    The part plan (``segment_part_output_plan``) adds the columns the report
    reads to recalculate the country's population-wide columns after the
    merge; the precompute plans each part's current-law result with it too.
    """
    options = {
        key: value
        for key, value in segment.simulation.options.items()
        if key != "segmented"
    }
    options["region_group"] = list(segment.region_codes)
    return segment.simulation.model_copy(
        update={
            "options": options,
            "output_plan": segment_part_output_plan(segment.simulation.output_plan),
        }
    )


def calculate_segment(
    payload: object,
    *,
    calculator: Callable[
        [PlannedSimulationExecutionInput],
        SimulationCalculation | Mapping[str, pd.DataFrame],
    ] = calculate_simulation_frames,
    runtime: ObservabilityRuntime | None = None,
) -> SegmentResult:
    """Calculate one segment without persistence or report aggregation."""
    segment = SegmentInput.model_validate(payload)
    scoped = _scoped_simulation(segment)
    if calculator is calculate_simulation_frames:
        calculated = calculate_simulation_frames(
            scoped,
            runtime=runtime,
            stage_plan=V2_SEGMENT_STAGES,
        )
    else:
        calculated = calculator(scoped)
    if isinstance(calculated, SimulationCalculation):
        frames = calculated.frames
        provenance = calculated.calculation_provenance
        uk_local_authority_metadata = calculated.uk_local_authority_metadata
    else:
        frames = calculated
        provenance = None
        uk_local_authority_metadata = None
    validate_output_frames(frames, scoped.output_plan)
    parquet_payload, _ = serialize_simulation_frames(
        frames,
        calculation_provenance=provenance,
        uk_local_authority_metadata=uk_local_authority_metadata,
    )
    return SegmentResult(
        segment_index=segment.segment_index,
        role=segment.simulation.role,
        region_codes=segment.region_codes,
        parquet_payload=parquet_payload,
        payload_sha256=sha256(parquet_payload).hexdigest(),
    )


def _one_shared_value[Value](
    values: Sequence[Value | None],
    *,
    incomplete_message: str,
    mismatch_message: str,
) -> Value | None:
    """Keep the one value every segment holds, or None when none holds one.

    ``ValueError`` with ``incomplete_message`` when only some segments hold
    one, and with ``mismatch_message`` when they differ.
    """
    present = [value for value in values if value is not None]
    if not present:
        return None
    if len(present) != len(values):
        raise ValueError(incomplete_message)
    shared = present[0]
    if any(value != shared for value in present[1:]):
        raise ValueError(mismatch_message)
    return shared


def _merge_calculation_provenance(
    values: Sequence[SPMProvenance | None],
) -> SPMProvenance | None:
    """Keep one shared compact receipt only when every segment agrees."""
    return _one_shared_value(
        values,
        incomplete_message="segment calculation metadata is incomplete",
        mismatch_message="segment calculation provenance does not match",
    )


def _merge_uk_local_authority_metadata(
    values: Sequence[UKLocalAuthorityMetadata | None],
) -> UKLocalAuthorityMetadata | None:
    """Keep the segments' one UK local authority boundary record, or None.

    None when no segment holds one; ``ValueError`` when only some hold one or
    their records differ.
    """
    return _one_shared_value(
        values,
        incomplete_message="segment UK local authority metadata is incomplete",
        mismatch_message="segment UK local authority metadata does not match",
    )


def merge_segment_results(
    simulation: PlannedSimulationExecutionInput,
    payloads: Sequence[object],
    *,
    groups: Sequence[Sequence[str]] | None = None,
) -> SimulationCalculation:
    """Validate and merge all segment payloads into one national result.

    The result keeps the segments' shared SPM receipt and UK local authority
    boundary record, each when every segment holds the same one.
    """
    expected = build_segment_inputs(simulation, groups=groups)
    results = [SegmentResult.model_validate(payload) for payload in payloads]
    by_index = _results_by_segment_index(results, expected_count=len(expected))
    decoded = _decode_segments_in_order(simulation, expected, by_index)
    merged = _merge_entity_frames(decoded.frames)
    validate_output_frames(merged, simulation.output_plan)
    return SimulationCalculation(
        frames=merged,
        calculation_provenance=_merge_calculation_provenance(
            decoded.calculation_provenance
        ),
        uk_local_authority_metadata=_merge_uk_local_authority_metadata(
            decoded.uk_local_authority_metadata
        ),
        cache_outcome=None,
    )


def _results_by_segment_index(
    results: Sequence[SegmentResult], *, expected_count: int
) -> dict[int, SegmentResult]:
    """Index a complete set of segment results, rejecting a duplicate index."""
    if len(results) != expected_count:
        msg = "API v2 segmented calculation returned an incomplete result set"
        raise ValueError(msg)
    by_index: dict[int, SegmentResult] = {}
    for result in results:
        if result.segment_index in by_index:
            msg = "API v2 segmented calculation returned a duplicate index"
            raise ValueError(msg)
        by_index[result.segment_index] = result
    return by_index


@dataclass(frozen=True)
class _DecodedSegments:
    """Each segment's frames and the metadata stored with them, in partition order."""

    frames: list[dict[str, pd.DataFrame]]
    calculation_provenance: list[SPMProvenance | None]
    uk_local_authority_metadata: list[UKLocalAuthorityMetadata | None]


def _decode_segments_in_order(
    simulation: PlannedSimulationExecutionInput,
    expected: Sequence[SegmentInput],
    by_index: Mapping[int, SegmentResult],
) -> _DecodedSegments:
    """Decode each planned segment's result, in partition order.

    Each result must exist and name the simulation's role and its segment's
    region group.
    """
    frames: list[dict[str, pd.DataFrame]] = []
    calculation_provenance: list[SPMProvenance | None] = []
    uk_local_authority_metadata: list[UKLocalAuthorityMetadata | None] = []
    for segment in expected:
        result = by_index.get(segment.segment_index)
        if result is None:
            msg = "API v2 segmented calculation omitted a segment"
            raise ValueError(msg)
        if result.role is not simulation.role:
            msg = "API v2 segment result names another simulation role"
            raise ValueError(msg)
        if result.region_codes != segment.region_codes:
            msg = "API v2 segment result names another region group"
            raise ValueError(msg)
        frames.append(deserialize_simulation_frames(result.parquet_payload))
        calculation_provenance.append(
            deserialize_calculation_provenance(result.parquet_payload)
        )
        uk_local_authority_metadata.append(
            deserialize_uk_local_authority_metadata(result.parquet_payload)
        )
    return _DecodedSegments(
        frames=frames,
        calculation_provenance=calculation_provenance,
        uk_local_authority_metadata=uk_local_authority_metadata,
    )


def _merge_entity_frames(
    decoded: Sequence[Mapping[str, pd.DataFrame]],
) -> dict[str, pd.DataFrame]:
    """Concatenate each entity's segment frames, which must share one schema.

    Every segment must have the same entities and column dtypes, and each
    merged entity must have unique identifiers.
    """
    expected_entities = set(decoded[0])
    if any(set(frames) != expected_entities for frames in decoded[1:]):
        msg = "API v2 segment entity schemas do not match"
        raise ValueError(msg)
    merged: dict[str, pd.DataFrame] = {}
    for entity in sorted(expected_entities):
        parts = [frames[entity] for frames in decoded]
        first_dtypes = {column: str(dtype) for column, dtype in parts[0].dtypes.items()}
        for part in parts[1:]:
            if {
                column: str(dtype) for column, dtype in part.dtypes.items()
            } != first_dtypes:
                msg = "API v2 segment column dtypes do not match"
                raise ValueError(msg)
        frame = pd.concat(parts, ignore_index=True)
        identifier = f"{entity}_id"
        if identifier not in frame:
            msg = f"API v2 segment entity {entity!r} has no identifier"
            raise ValueError(msg)
        if frame[identifier].duplicated().any():
            msg = f"API v2 segment entity {entity!r} has duplicate IDs"
            raise ValueError(msg)
        merged[entity] = frame
    return merged
