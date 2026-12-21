"""Foundational tests for API v2-owned segmented execution."""

from __future__ import annotations

import ast
from pathlib import Path
from types import MappingProxyType, SimpleNamespace

import pytest
from policyengine_simulation_contract.run_contracts import (
    PlannedSimulationExecutionInput,
    SimulationRole,
)
from policyengine_simulation_executor.prebuilt_cache import (
    partition as segment_tables,
)
from policyengine_simulation_executor.run_execution import local_area_datasets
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
from policyengine_simulation_executor.run_execution.segmentation import (
    build_segment_inputs,
    calculate_segment,
)
from pydantic import ValidationError
from run_execution_support import bundle_provenance, planned_simulation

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


UK_NATIONAL_DATASET = "microcosm_uk_2024_25"
UK_LOCAL_AREA_DATASET = "microcosm_uk_2024_25_dense"
# Each UK dataset, by its dataset kind.
UK_DATASET_KINDS = {"default": UK_NATIONAL_DATASET, "local_area": UK_LOCAL_AREA_DATASET}
# The dataset kinds a UK-wide run is split on: the UK-wide dataset in 20
# groups of constituencies (task 4.3 · 1), the local-area dataset in 40
# (task 4.3 · 1a).
UK_SPLIT_DATASET_KINDS = ("default", "local_area")
# The two household columns a UK part stores beyond the UK output plan, which
# its merge reads to calculate the household wealth tenth and the relative
# poverty line after housing costs over every household.
UK_PART_COLUMNS = ("equiv_hbai_household_net_income_ahc", "total_wealth")


def _route_uk_area_regions(monkeypatch) -> None:
    """Make the installed release route UK area regions to the local-area dataset."""
    monkeypatch.setattr(local_area_datasets, "uk_area_regions_routed", lambda: True)
    monkeypatch.setattr(
        local_area_datasets,
        "routed_uk_area_dataset_name",
        lambda: UK_LOCAL_AREA_DATASET,
    )


def _uk_simulation(
    role: SimulationRole = SimulationRole.BASELINE,
    *,
    region: str = "uk",
    dataset: str = UK_NATIONAL_DATASET,
    policy: dict | None = None,
) -> PlannedSimulationExecutionInput:
    """Return a planned UK simulation of ``region`` on ``dataset``."""
    payload = planned_simulation(role).model_dump(mode="json")
    provenance = bundle_provenance()
    payload["geography"] = {"country": "uk", "region": region}
    payload["bundle"] = provenance.model_copy(
        update={
            "country_package_name": "policyengine-uk",
            "country_package_version": "3.0.1",
            "dataset": provenance.dataset.model_copy(
                update={
                    "identity": dataset,
                    "uri": f"hf://policyengine/microcosm-uk/{dataset}.h5@revision",
                }
            ),
        }
    ).model_dump(mode="json")
    payload["output_plan"]["country"] = "uk"
    if policy is not None:
        payload["policy"] = policy
    return PlannedSimulationExecutionInput.model_validate(payload)


def _uk_parts(dataset_kind: str) -> list[list[str]]:
    """Return the UK's parts on a dataset kind, or none before the UK has any."""
    tables = getattr(segment_tables, "SEGMENT_REGION_GROUPS", {})
    return [list(part) for part in tables.get(("uk", dataset_kind), ())]


@pytest.mark.parametrize("dataset_kind", UK_SPLIT_DATASET_KINDS)
def test_uk_wide_runs_split_on_each_split_dataset(
    monkeypatch, dataset_kind: str
) -> None:
    # A UK-wide simulation on either dataset is calculated in that dataset's
    # groups of constituencies, as a whole-US simulation is in its parts.
    _route_uk_area_regions(monkeypatch)
    simulation = _uk_simulation(dataset=UK_DATASET_KINDS[dataset_kind])
    parts = _uk_parts(dataset_kind)

    assert parts, f"the UK has no parts on its {dataset_kind} dataset"
    assert should_segment_cliff_calculation(simulation) is True
    assert should_segment_simulation(simulation) is True
    assert segment_region_groups("uk", dataset_kind) == parts
    assert [
        list(segment.region_codes) for segment in build_segment_inputs(simulation)
    ] == parts
    codes = [code for part in parts for code in part]
    assert len(codes) == len(set(codes))


@pytest.mark.parametrize("dataset_kind", UK_SPLIT_DATASET_KINDS)
def test_the_uk_parts_are_constituency_groups_the_model_adds_nothing_to(
    dataset_kind: str,
) -> None:
    # The parts name constituencies only, and no region type joins the last
    # part, so the parts for the installed model are the table's.
    from importlib import import_module

    model = import_module("policyengine.tax_benefit_models.uk").model
    parts = _uk_parts(dataset_kind)

    assert parts, f"the UK has no parts on its {dataset_kind} dataset"
    assert segment_tables.SEGMENT_REGION_TYPE[("uk", dataset_kind)] == (
        ("constituency",),
        None,
    )
    assert len(parts) <= segment_tables.MAX_SEGMENT_COUNT
    assert segment_region_groups_for_model("uk", model, dataset_kind) == parts


@pytest.mark.parametrize(
    "region", ["country/england", "country/wales", "constituency/E14001063"]
)
def test_a_uk_nation_never_splits(monkeypatch, region: str) -> None:
    # A nation, or one constituency, is calculated whole on either dataset;
    # the UK-wide simulation beside it is split.
    _route_uk_area_regions(monkeypatch)
    for dataset in UK_DATASET_KINDS.values():
        simulation = _uk_simulation(region=region, dataset=dataset)

        assert should_segment_cliff_calculation(simulation) is False
        assert should_segment_simulation(simulation) is False
    assert should_segment_cliff_calculation(_uk_simulation()) is True


@pytest.mark.parametrize(
    "parameter",
    [
        "gov.contrib.policyengine.employer_ni.capital_incidence",
        "gov.contrib.policyengine.employer_ni.consumer_incidence",
        "gov.contrib.policyengine.budget.nhs",
        "gov.dfe.education_spending",
        "gov.dhsc.spending",
        "gov.dft.spending",
    ],
)
def test_an_employer_ni_incidence_reform_never_splits(parameter: str) -> None:
    # The UK model spreads these reforms' totals over every household of the
    # simulation, so a UK-wide reform of any of them is calculated whole; a
    # reform of another parameter is still split.
    reform = _uk_simulation(
        SimulationRole.REFORM,
        policy={parameter: {"2026-01-01.2100-12-31": 0.5}},
    )
    income_tax_reform = _uk_simulation(
        SimulationRole.REFORM,
        policy={
            "gov.hmrc.income_tax.rates.uk[0].rate": {"2026-01-01.2100-12-31": 0.21}
        },
    )

    assert should_segment_cliff_calculation(reform) is False
    assert should_segment_simulation(reform) is False
    assert should_segment_cliff_calculation(income_tax_reform) is True


class _StopAfterScopingError(Exception):
    """Raised by a recording calculator once it has the part it was given."""


def _part_plan(simulation: PlannedSimulationExecutionInput):
    """Return the output plan the first part of ``simulation`` is calculated with."""
    received = []

    def record(scoped):
        received.append(scoped)
        raise _StopAfterScopingError

    first_part = (
        _uk_parts("default")[0]
        if simulation.geography.country == "uk"
        else US_REGION_GROUPS[0]
    )
    with pytest.raises(_StopAfterScopingError):
        calculate_segment(
            {
                "simulation": simulation,
                "segment_index": 0,
                "region_codes": tuple(first_part),
            },
            calculator=record,
        )
    (scoped,) = received
    return scoped.output_plan


def test_a_uk_part_also_stores_the_columns_its_merge_recalculates() -> None:
    # A UK part adds two household columns to its own plan, as extra model
    # outputs; the UK simulation's own plan, and a US part's, are unchanged.
    uk_simulation = _uk_simulation()
    us_simulation = planned_simulation(SimulationRole.BASELINE)

    uk_part_plan = _part_plan(uk_simulation)

    whole = {entity.entity: entity for entity in uk_simulation.output_plan.entities}
    part = {entity.entity: entity for entity in uk_part_plan.entities}
    assert set(part) == set(whole)
    assert part["person"] == whole["person"]
    assert part["household"].materialized_variables == tuple(
        sorted({*whole["household"].materialized_variables, *UK_PART_COLUMNS})
    )
    assert part["household"].additional_variables == tuple(
        sorted({*whole["household"].additional_variables, *UK_PART_COLUMNS})
    )
    assert uk_part_plan.requirements == uk_simulation.output_plan.requirements
    assert _part_plan(us_simulation) == us_simulation.output_plan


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
