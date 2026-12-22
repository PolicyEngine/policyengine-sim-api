"""Unit tests for API v2 segment calculation and merging."""

from __future__ import annotations

from hashlib import sha256
from types import MappingProxyType

import pandas as pd
import pytest
from policyengine_simulation_contract.run_contracts import (
    PlannedSimulationExecutionInput,
    SimulationRole,
)
from policyengine_simulation_contract.spm import (
    SPMProvenance,
    SPMRuntimeVersions,
    SPMSelection,
    build_spm_provenance,
)
from policyengine_simulation_contract.uk_geography import (
    UKLocalAuthorityBoundaryVersion,
    UKLocalAuthorityMetadata,
)
from policyengine_simulation_executor.prebuilt_cache import (
    partition as segment_tables,
)
from policyengine_simulation_executor.run_execution import (
    SegmentResult,
    SimulationCalculation,
    build_segment_inputs,
    calculate_segment,
    merge_segment_results,
    should_segment_simulation,
)
from policyengine_simulation_executor.run_files import (
    serialize_simulation_frames,
)
from run_execution_support import planned_simulation


def _frames(index: int) -> dict[str, pd.DataFrame]:
    return {
        "household": pd.DataFrame(
            {
                "household_id": pd.Series([index], dtype="int64"),
                "household_net_income": pd.Series([index + 0.5], dtype="float32"),
            }
        ),
        "person": pd.DataFrame(
            {
                "age": pd.Series([30 + index], dtype="int16"),
                "household_id": pd.Series([index], dtype="int64"),
                "person_id": pd.Series([100 + index], dtype="int64"),
            }
        ),
    }


def _results(
    simulation: PlannedSimulationExecutionInput, provenance: SPMProvenance | None = None
) -> list[SegmentResult]:
    results = []
    for segment in build_segment_inputs(simulation):
        payload, _ = serialize_simulation_frames(
            _frames(segment.segment_index), calculation_provenance=provenance
        )
        results.append(
            SegmentResult(
                segment_index=segment.segment_index,
                role=simulation.role,
                region_codes=segment.region_codes,
                parquet_payload=payload,
                payload_sha256=sha256(payload).hexdigest(),
            )
        )
    return results


def _spm_provenance() -> SPMProvenance:
    """Build an explicit test fixture, not installed runtime version metadata."""
    selection = SPMSelection(
        forecast_content_sha256="f" * 64,
        scenario="official",
        geography_kind="national",
        geography_id=None,
        county_vintage="2020",
        as_of=None,
    )
    return build_spm_provenance(
        forecast_id="test-forecast",
        forecast_sha256="f" * 64,
        selection=selection,
        years=("2026",),
        runtime_versions=SPMRuntimeVersions(
            policyengine="test-fixture",
            policyengine_core="test-fixture",
            policyengine_us="test-fixture",
            spm_calculator="test-fixture",
        ),
    )


def test_merge_preserves_one_identical_compact_spm_receipt() -> None:
    simulation = planned_simulation(SimulationRole.BASELINE)
    receipt = _spm_provenance()

    calculated = merge_segment_results(simulation, _results(simulation, receipt))

    assert calculated.calculation_provenance == receipt
    assert isinstance(calculated.calculation_provenance, SPMProvenance)


@pytest.mark.parametrize("difference", ["missing", "scenario", "versions", "years"])
def test_merge_rejects_missing_or_incompatible_segment_spm_receipts(
    difference: str,
) -> None:
    simulation = planned_simulation(SimulationRole.BASELINE)
    receipt = _spm_provenance()
    results = _results(simulation, receipt)
    alternative = {
        "missing": None,
        "scenario": receipt.model_copy(update={"scenario": "alternative"}),
        "versions": receipt.model_copy(
            update={
                "runtime_versions": receipt.runtime_versions.model_copy(
                    update={"policyengine": "different-test-fixture"}
                )
            }
        ),
        "years": receipt.model_copy(update={"years": ("2027",)}),
    }[difference]
    payload, _ = serialize_simulation_frames(
        _frames(0), calculation_provenance=alternative
    )
    results[0] = results[0].model_copy(
        update={
            "parquet_payload": payload,
            "payload_sha256": sha256(payload).hexdigest(),
        }
    )

    with pytest.raises(ValueError, match="segment calculation"):
        merge_segment_results(simulation, results)


LAD22_RECORD = UKLocalAuthorityMetadata(
    boundary_version=UKLocalAuthorityBoundaryVersion.LAD22
)
LAD23_RECORD = UKLocalAuthorityMetadata(
    boundary_version=UKLocalAuthorityBoundaryVersion.LAD23
)


def test_merge_carries_one_uk_local_authority_record() -> None:
    # Each part's boundary record travels in its payload; parts that all hold
    # the same one give it to the merged calculation, and parts that hold none
    # give none.
    simulation = planned_simulation(SimulationRole.BASELINE)

    def parts_holding(record: UKLocalAuthorityMetadata | None) -> list[SegmentResult]:
        return [
            calculate_segment(
                segment,
                calculator=lambda _scoped, index=segment.segment_index: (
                    SimulationCalculation(
                        frames=_frames(index),
                        uk_local_authority_metadata=record,
                    )
                ),
            )
            for segment in build_segment_inputs(simulation)
        ]

    with_record = merge_segment_results(simulation, parts_holding(LAD23_RECORD))
    without_record = merge_segment_results(simulation, parts_holding(None))

    assert with_record.uk_local_authority_metadata == LAD23_RECORD
    assert without_record.uk_local_authority_metadata is None


@pytest.mark.parametrize("difference", ["different", "missing"])
def test_merge_refuses_different_uk_local_authority_records(difference: str) -> None:
    # A part whose boundary record differs from the others', or which holds
    # none while the others hold one, stops the merge.
    simulation = planned_simulation(SimulationRole.BASELINE)
    first_part_record = {"different": LAD22_RECORD, "missing": None}[difference]
    results = []
    for segment in build_segment_inputs(simulation):
        payload, _ = serialize_simulation_frames(
            _frames(segment.segment_index),
            uk_local_authority_metadata=(
                first_part_record if segment.segment_index == 0 else LAD23_RECORD
            ),
        )
        results.append(
            SegmentResult(
                segment_index=segment.segment_index,
                role=simulation.role,
                region_codes=segment.region_codes,
                parquet_payload=payload,
                payload_sha256=sha256(payload).hexdigest(),
            )
        )

    with pytest.raises(ValueError, match="UK local authority"):
        merge_segment_results(simulation, results)


def test_eligibility_matches_the_supported_national_shape() -> None:
    simulation = planned_simulation(SimulationRole.BASELINE)
    requirements = simulation.output_plan.requirements
    assert should_segment_simulation(simulation) is True
    assert (
        should_segment_simulation(
            simulation.model_copy(update={"options": {"segmented": False}})
        )
        is False
    )
    assert (
        should_segment_simulation(
            simulation.model_copy(
                update={
                    "geography": simulation.geography.model_copy(
                        update={"region": "state/ca"}
                    )
                }
            )
        )
        is False
    )
    assert (
        should_segment_simulation(
            simulation.model_copy(
                update={
                    "output_plan": simulation.output_plan.model_copy(
                        update={
                            "requirements": requirements.model_copy(
                                update={"include_cliff_impacts": True}
                            )
                        }
                    )
                }
            )
        )
        is False
    )


def test_a_country_without_parts_is_refused_before_its_dataset_is_read(
    monkeypatch,
) -> None:
    # A UK simulation's dataset kind reads the installed bundle; with no UK
    # parts, building its parts refuses it without reading the bundle. The UK
    # has parts, so this test takes them out of the table.
    from policyengine_simulation_executor.run_execution import local_area_datasets

    monkeypatch.setattr(
        segment_tables,
        "SEGMENT_REGION_GROUPS",
        MappingProxyType(
            {
                table_key: parts
                for table_key, parts in segment_tables.SEGMENT_REGION_GROUPS.items()
                if table_key[0] != "uk"
            }
        ),
    )

    bundle_reads: list[str] = []

    def record_bundle_read() -> bool:
        bundle_reads.append("uk_area_regions_routed")
        return False

    monkeypatch.setattr(
        local_area_datasets, "uk_area_regions_routed", record_bundle_read
    )
    simulation = planned_simulation(SimulationRole.BASELINE)
    uk_simulation = simulation.model_copy(
        update={
            "geography": simulation.geography.model_copy(
                update={"country": "uk", "region": "uk"}
            )
        }
    )

    with pytest.raises(ValueError, match="no national partition"):
        build_segment_inputs(uk_simulation)
    assert bundle_reads == []


def test_builds_twenty_single_policy_segment_inputs() -> None:
    simulation = planned_simulation(SimulationRole.REFORM)

    segments = build_segment_inputs(simulation)

    assert len(segments) == 20
    assert {segment.segment_index for segment in segments} == set(range(20))
    assert all(segment.simulation.role is SimulationRole.REFORM for segment in segments)
    assert all(segment.simulation.policy == simulation.policy for segment in segments)


def test_segment_calculation_scopes_one_group_and_preserves_dtypes() -> None:
    simulation = planned_simulation(SimulationRole.BASELINE)
    segment = build_segment_inputs(simulation)[0]
    received = []

    def calculator(scoped):
        received.append(scoped)
        return SimulationCalculation(frames=_frames(0))

    result = calculate_segment(segment, calculator=calculator)
    merged = merge_segment_results(
        simulation,
        [
            calculate_segment(
                item,
                calculator=lambda scoped, index=item.segment_index: (
                    SimulationCalculation(frames=_frames(index))
                ),
            )
            for item in build_segment_inputs(simulation)
        ],
    )

    assert received[0].options["region_group"] == list(segment.region_codes)
    assert "segmented" not in received[0].options
    assert result.role is SimulationRole.BASELINE
    assert str(merged.frames["household"]["household_net_income"].dtype) == "float32"
    assert str(merged.frames["person"]["age"].dtype) == "int16"
    assert merged.frames["household"]["household_id"].tolist() == list(range(20))


def test_merge_rejects_missing_duplicate_and_cross_role_results() -> None:
    simulation = planned_simulation(SimulationRole.BASELINE)
    results = _results(simulation)

    with pytest.raises(ValueError, match="incomplete"):
        merge_segment_results(simulation, results[:-1])
    with pytest.raises(ValueError, match="duplicate index"):
        merge_segment_results(simulation, [*results[:-1], results[0]])
    with pytest.raises(ValueError, match="another simulation role"):
        merge_segment_results(
            simulation,
            [
                results[0].model_copy(update={"role": SimulationRole.REFORM}),
                *results[1:],
            ],
        )


def test_merge_rejects_duplicate_entity_ids_across_groups() -> None:
    simulation = planned_simulation(SimulationRole.BASELINE)
    results = _results(simulation)
    duplicate_payload, _ = serialize_simulation_frames(_frames(0))
    results[1] = results[1].model_copy(
        update={
            "parquet_payload": duplicate_payload,
            "payload_sha256": sha256(duplicate_payload).hexdigest(),
        }
    )

    with pytest.raises(ValueError, match="duplicate IDs"):
        merge_segment_results(simulation, results)


def _with_frames(
    result: SegmentResult, frames: dict[str, pd.DataFrame]
) -> SegmentResult:
    payload, _ = serialize_simulation_frames(frames)
    return result.model_copy(
        update={
            "parquet_payload": payload,
            "payload_sha256": sha256(payload).hexdigest(),
        }
    )


def test_merge_rejects_a_result_set_that_omits_a_segment() -> None:
    simulation = planned_simulation(SimulationRole.BASELINE)
    results = _results(simulation)
    results[-1] = results[-1].model_copy(update={"segment_index": 99})

    with pytest.raises(
        ValueError, match=r"^API v2 segmented calculation omitted a segment$"
    ):
        merge_segment_results(simulation, results)


def test_merge_rejects_a_result_for_another_region_group() -> None:
    simulation = planned_simulation(SimulationRole.BASELINE)
    results = _results(simulation)
    results[0] = results[0].model_copy(update={"region_codes": results[1].region_codes})

    with pytest.raises(
        ValueError, match=r"^API v2 segment result names another region group$"
    ):
        merge_segment_results(simulation, results)


def test_merge_rejects_segments_with_different_entities() -> None:
    simulation = planned_simulation(SimulationRole.BASELINE)
    results = _results(simulation)
    results[1] = _with_frames(results[1], {"household": _frames(1)["household"]})

    with pytest.raises(
        ValueError, match=r"^API v2 segment entity schemas do not match$"
    ):
        merge_segment_results(simulation, results)


def test_merge_rejects_segments_with_different_column_dtypes() -> None:
    simulation = planned_simulation(SimulationRole.BASELINE)
    results = _results(simulation)
    frames = _frames(1)
    frames["household"] = frames["household"].astype(
        {"household_net_income": "float64"}
    )
    results[1] = _with_frames(results[1], frames)

    with pytest.raises(
        ValueError, match=r"^API v2 segment column dtypes do not match$"
    ):
        merge_segment_results(simulation, results)


def test_merge_rejects_an_entity_without_its_identifier(monkeypatch) -> None:
    # The serializer refuses frames without an identifier, so only a payload
    # written elsewhere could decode to one; decode every segment to one.
    from policyengine_simulation_executor.run_execution import segmentation

    without_identifier = {
        **_frames(0),
        "household": _frames(0)["household"].drop(columns="household_id"),
    }
    monkeypatch.setattr(
        segmentation,
        "deserialize_simulation_frames",
        lambda _payload: without_identifier,
    )
    simulation = planned_simulation(SimulationRole.BASELINE)

    with pytest.raises(
        ValueError, match=r"^API v2 segment entity 'household' has no identifier$"
    ):
        merge_segment_results(simulation, _results(simulation))


def test_a_simulation_run_on_its_own_is_segmented_and_merged_like_a_report_side() -> (
    None
):
    # A US national simulation run started on its own takes the segmented
    # path, as a report's baseline or reform does.
    simulation = planned_simulation(SimulationRole.BASELINE).model_copy(
        update={"role": SimulationRole.STANDALONE}
    )

    segments = build_segment_inputs(simulation)
    merged = merge_segment_results(simulation, _results(simulation))

    assert should_segment_simulation(simulation)
    assert len(segments) == 20
    assert {segment.simulation.role for segment in segments} == {
        SimulationRole.STANDALONE
    }
    assert set(merged.frames) == {"household", "person"}
