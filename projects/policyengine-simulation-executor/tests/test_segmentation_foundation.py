"""Foundational tests for API v2-owned segmented execution."""

from __future__ import annotations

import ast
from pathlib import Path
from types import MappingProxyType, SimpleNamespace

import pytest
from policyengine_simulation_contract.run_contracts import SimulationRole
from policyengine_simulation_executor.prebuilt_cache import (
    partition as segment_tables,
)
from policyengine_simulation_executor.run_execution.partition import (
    US_REGION_GROUPS,
    segment_region_groups,
    segment_region_groups_for_model,
    should_segment_cliff_calculation,
    should_segment_simulation,
)
from policyengine_simulation_executor.run_execution.segment_contracts import (
    SegmentInput,
)
from pydantic import ValidationError
from run_execution_support import planned_simulation

PROJECT = Path(__file__).resolve().parents[1]
PACKAGE = PROJECT / "src" / "policyengine_simulation_executor"
FORBIDDEN_IMPORTS = {
    "policyengine_simulation_executor.artifact_keys",
    "policyengine_simulation_executor.baseline_artifacts",
    "policyengine_simulation_executor.national_partition",
    "policyengine_simulation_executor.precompute",
    "policyengine_simulation_executor.precompute_models",
    "policyengine_simulation_executor.segmented_national_reduce",
    "src.modal._image_setup",
    "src.modal.precompute_app",
    "src.modal.segmented_national",
}


def test_us_partition_has_twenty_unique_groups_and_complete_state_coverage() -> None:
    groups = segment_region_groups("us")

    assert groups is not None
    assert len(groups) == 20
    assert all(groups)
    flattened = [code for group in groups for code in group]
    assert len(flattened) == len(set(flattened)) == 51
    assert set(flattened) == {code for group in US_REGION_GROUPS for code in group}
    assert segment_region_groups("uk") is None


def test_partition_returns_independent_mutable_copies() -> None:
    first = segment_region_groups("us")
    second = segment_region_groups("us")
    assert first is not None
    assert second is not None

    first[-1].append("state/test")

    assert "state/test" not in second[-1]


def test_new_model_regions_are_added_to_the_final_group_in_canonical_order() -> None:
    model = SimpleNamespace(
        region_registry=SimpleNamespace(
            regions=[
                SimpleNamespace(code="state/zz", region_type="state"),
                SimpleNamespace(code="state/aa", region_type="state"),
                SimpleNamespace(code="district/1", region_type="district"),
            ]
        )
    )

    groups = segment_region_groups_for_model("us", model)

    assert groups[-1][-2:] == ["state/aa", "state/zz"]


def test_segment_input_rejects_duplicate_or_non_state_regions() -> None:
    simulation = planned_simulation(SimulationRole.BASELINE)

    with pytest.raises(ValidationError, match="must be unique"):
        SegmentInput(
            simulation=simulation,
            segment_index=0,
            region_codes=("state/ca", "state/ca"),
        )
    with pytest.raises(ValidationError, match="state regions"):
        SegmentInput(
            simulation=simulation,
            segment_index=0,
            region_codes=("district/1",),
        )


def test_segment_region_groups_reads_the_country_table(monkeypatch) -> None:
    # A country's parts, and the region type its new regions join them by,
    # come from tables keyed by country and dataset kind.
    uk_default_parts = (("country/england",), ("country/scotland", "country/wales"))
    uk_local_area_parts = (("constituency/a", "constituency/b"), ("constituency/c",))
    monkeypatch.setattr(
        segment_tables,
        "SEGMENT_REGION_GROUPS",
        MappingProxyType(
            {
                ("us", "default"): US_REGION_GROUPS,
                ("uk", "default"): uk_default_parts,
                ("uk", "local_area"): uk_local_area_parts,
            }
        ),
        raising=False,
    )
    monkeypatch.setattr(
        segment_tables,
        "SEGMENT_REGION_TYPE",
        MappingProxyType(
            {
                ("us", "default"): (("state",), "state"),
                ("uk", "default"): (("country",), None),
                ("uk", "local_area"): (("constituency",), "constituency"),
            }
        ),
        raising=False,
    )
    uk_model = SimpleNamespace(
        region_registry=SimpleNamespace(
            regions=[
                SimpleNamespace(code="constituency/d", region_type="constituency"),
                SimpleNamespace(code="country/scotland", region_type="country"),
                SimpleNamespace(code="country/northern_ireland", region_type="country"),
            ]
        )
    )

    assert segment_region_groups("uk") == [
        ["country/england"],
        ["country/scotland", "country/wales"],
    ]
    assert segment_region_groups("uk", "local_area") == [
        ["constituency/a", "constituency/b"],
        ["constituency/c"],
    ]
    assert segment_region_groups("us") == [list(group) for group in US_REGION_GROUPS]
    assert segment_region_groups("us", "local_area") is None
    # Only regions of the joining type join the last part; with no joining
    # type, none does.
    assert segment_region_groups_for_model("uk", uk_model, "local_area") == [
        ["constituency/a", "constituency/b"],
        ["constituency/c", "constituency/d"],
    ]
    assert segment_region_groups_for_model("uk", uk_model) == [
        ["country/england"],
        ["country/scotland", "country/wales"],
    ]


def test_a_country_without_parts_never_splits(monkeypatch) -> None:
    # With no parts for its country, a national simulation runs whole, and
    # no part of it is accepted.
    simulation = planned_simulation(SimulationRole.BASELINE)
    monkeypatch.setattr(
        segment_tables, "SEGMENT_REGION_GROUPS", MappingProxyType({}), raising=False
    )

    assert should_segment_cliff_calculation(simulation) is False
    assert should_segment_simulation(simulation) is False
    with pytest.raises(ValidationError, match="no parts"):
        SegmentInput(
            simulation=simulation,
            segment_index=0,
            region_codes=("state/ca",),
        )


def test_a_never_split_prefix_keeps_a_run_whole(monkeypatch) -> None:
    # A reform of a parameter under one of its country's never-split prefixes
    # runs whole; a reform of any other parameter is still split.
    simulation = planned_simulation(SimulationRole.REFORM)
    monkeypatch.setattr(
        segment_tables,
        "UNSPLIT_POLICY_PREFIXES",
        MappingProxyType({"us": ("gov.contrib.whole_country.",)}),
        raising=False,
    )
    whole_country_reform = simulation.model_copy(
        update={
            "policy": {
                **simulation.policy,
                "gov.contrib.whole_country.rate": {"2026": 1},
            }
        }
    )

    assert should_segment_cliff_calculation(whole_country_reform) is False
    assert should_segment_simulation(whole_country_reform) is False
    assert should_segment_cliff_calculation(simulation) is True


def test_worker_feature_modules_do_not_import_v1_feature_implementations() -> None:
    feature_paths = list((PACKAGE / "run_execution").glob("*.py"))
    cache_package = PACKAGE / "prebuilt_cache"
    if cache_package.exists():
        feature_paths.extend(cache_package.glob("*.py"))

    violations: list[str] = []
    for path in feature_paths:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                imported = [node.module or ""]
            else:
                continue
            violations.extend(
                f"{path.name}: {module}"
                for module in imported
                if module in FORBIDDEN_IMPORTS
            )

    assert violations == []
