"""The groups of constituencies a UK-wide API v2 run is calculated in.

Each UK dataset is split: the UK-wide dataset into 20 groups (task 4.3 · 1),
the local-area dataset into 40 (task 4.3 · 1a). Each dataset's groups
together hold each constituency the installed .py registers exactly once, so
every household is in one part.
"""

from __future__ import annotations

from hashlib import sha256
from importlib import import_module

import pytest
from policyengine.core.scoping_strategy import RegionGroupStrategy, RowFilterStrategy
from policyengine_simulation_contract.run_contracts import SimulationRole
from policyengine_simulation_executor import region_resolution
from policyengine_simulation_executor.prebuilt_cache import partition
from policyengine_simulation_executor.prebuilt_cache.partition import (
    UK_REGION_GROUPS,
    US_REGION_GROUPS,
)
from policyengine_simulation_executor.run_execution.segment_contracts import (
    SegmentResult,
)
from pydantic import ValidationError

CONSTITUENCY_PREFIX = "constituency/"
# How many groups of constituencies each UK dataset is split into.
UK_PART_COUNTS = {"default": 20, "local_area": 40}
SPLIT_DATASET_KINDS = tuple(UK_PART_COUNTS)
US_PART_COUNT = 20


@pytest.fixture(scope="module")
def uk_country_module():
    """Return the installed .py's UK module, as ``simulation_runtime`` loads it."""
    return import_module("policyengine.tax_benefit_models.uk")


def test_both_uk_datasets_are_split() -> None:
    assert list(UK_REGION_GROUPS) == list(SPLIT_DATASET_KINDS)


@pytest.mark.parametrize("dataset_kind", SPLIT_DATASET_KINDS)
def test_each_uk_dataset_is_split_into_its_groups_of_constituencies(
    dataset_kind: str,
) -> None:
    parts = UK_REGION_GROUPS.get(dataset_kind, ())

    assert len(parts) == UK_PART_COUNTS[dataset_kind]
    for part in parts:
        assert part
        assert list(part) == sorted(part)
        assert all(code.startswith(CONSTITUENCY_PREFIX) for code in part)


@pytest.mark.parametrize("dataset_kind", SPLIT_DATASET_KINDS)
def test_the_parts_hold_each_constituency_py_registers_once(
    uk_country_module, dataset_kind: str
) -> None:
    # No region type joins the last part, so a constituency a later .py
    # registers would be in no part; this fails first. It holds for each
    # dataset that is split, as each part's data check assumes.
    registered = [
        region.code
        for region in uk_country_module.model.region_registry.get_by_type(
            "constituency"
        )
    ]
    codes = [code for part in UK_REGION_GROUPS.get(dataset_kind, ()) for code in part]

    assert len(codes) == len(set(codes))
    assert sorted(codes) == sorted(registered)


@pytest.mark.parametrize("dataset_kind", SPLIT_DATASET_KINDS)
def test_each_part_keeps_the_households_of_its_constituencies(
    monkeypatch, uk_country_module, dataset_kind: str
) -> None:
    monkeypatch.setattr(
        region_resolution, "resolve_dataset_reference", lambda _country: "uk-data"
    )
    parts = UK_REGION_GROUPS.get(dataset_kind, ())
    assert parts

    for part in parts:
        resolution = region_resolution._resolve_region_group(
            country_module=uk_country_module,
            country="uk",
            params={"region_group": list(part)},
        )

        assert resolution.scoping_strategy == RegionGroupStrategy(
            members=[
                RowFilterStrategy(
                    variable_name="constituency_code_oa",
                    variable_value=code.removeprefix(CONSTITUENCY_PREFIX),
                )
                for code in part
            ]
        )


def test_a_part_index_runs_up_to_the_most_parts_one_run_has() -> None:
    # The local-area dataset's 40 parts are numbered 0 to 39, while a whole-US
    # run keeps its 20; a part's result takes any index below the most parts
    # one run has, and no other.
    payload = b"part"

    def part_result(segment_index: int) -> SegmentResult:
        return SegmentResult(
            segment_index=segment_index,
            role=SimulationRole.BASELINE,
            region_codes=("constituency/E14001063",),
            parquet_payload=payload,
            payload_sha256=sha256(payload).hexdigest(),
        )

    assert len(US_REGION_GROUPS) == US_PART_COUNT
    assert max(UK_PART_COUNTS.values()) == partition.MAX_SEGMENT_COUNT
    assert part_result(partition.MAX_SEGMENT_COUNT - 1).segment_index == 39
    with pytest.raises(ValidationError, match="segment_index"):
        part_result(partition.MAX_SEGMENT_COUNT)
