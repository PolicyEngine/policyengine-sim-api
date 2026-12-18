"""Tests for country-aware Stage 12 output planning."""

from __future__ import annotations

from contextlib import contextmanager
from typing import TYPE_CHECKING
from uuid import UUID

import pandas as pd
import pytest
from policyengine.core import Simulation
from policyengine_simulation_contract.stage12_execution import (
    BundleProvenance,
    DatasetArtifactMediaType,
    DatasetArtifactReference,
    DatasetPopulationInput,
    DatasetProvenance,
    GeographySelection,
    ReportAggregate,
    ReportExecutionInput,
    SimulationExecutionInput,
    SimulationRole,
    Stage12OutputPlan,
)
from policyengine_simulation_executor.simulation_output_budget import US_TAX_TERMS
from policyengine_simulation_executor.stage12_runtime.output_planning import (
    apply_output_plan,
    resolve_cliff_output_plan,
    resolve_report_output_plan,
    resolve_simulation_output_plan,
    validate_output_frames,
)
from policyengine_simulation_observability.stages import Stage

if TYPE_CHECKING:
    from policyengine_simulation_contract.stage12_bundle import CountryId
    from pydantic import JsonValue

EVALUATION_ID = UUID("00000000-0000-0000-0000-000000000001")


def _bundle(country: CountryId) -> BundleProvenance:
    package_name, package_version, dataset = (
        ("policyengine-us", "1.764.6", "populace_us_2024")
        if country == "us"
        else ("policyengine-uk", "2.90.2", "populace_uk_2023")
    )
    return BundleProvenance(
        policyengine_version="5.2.0",
        country_package_name=package_name,
        country_package_version=package_version,
        dataset=DatasetProvenance(
            identity=dataset,
            uri=f"hf://policyengine/data/{dataset}.h5@revision",
            artifact_revision="revision",
            data_package_name="populace-data",
            data_package_version="0.1.0",
        ),
        bundle_manifest_sha256="b" * 64,
    )


def _simulation(
    country: CountryId,
    role: SimulationRole,
    *,
    policy: dict[str, JsonValue] | None = None,
    options: dict[str, JsonValue] | None = None,
    region: str | None = None,
) -> SimulationExecutionInput:
    bundle = _bundle(country)
    return SimulationExecutionInput(
        evaluation_id=EVALUATION_ID,
        simulation_execution_id=UUID(
            "00000000-0000-0000-0000-000000000002"
            if role is SimulationRole.BASELINE
            else "00000000-0000-0000-0000-000000000003"
        ),
        role=role,
        policy=policy or {},
        population=DatasetPopulationInput(
            artifact=DatasetArtifactReference(
                uri=bundle.dataset.uri,
                media_type=DatasetArtifactMediaType.HDF5,
                content_sha256="a" * 64,
            )
        ),
        year=2026,
        geography=GeographySelection(country=country, region=region or country),
        options=options or {},
        bundle=bundle,
    )


def _report(
    country: CountryId = "us",
    *,
    reform: dict[str, JsonValue] | None = None,
    include_cliffs: bool = False,
    aggregates: tuple[ReportAggregate, ...] = tuple(ReportAggregate),
    region: str | None = None,
) -> ReportExecutionInput:
    options: dict[str, JsonValue] = {"include_cliffs": True} if include_cliffs else {}
    return ReportExecutionInput(
        evaluation_id=EVALUATION_ID,
        baseline=_simulation(
            country,
            SimulationRole.BASELINE,
            options=options,
            region=region,
        ),
        reform=_simulation(
            country,
            SimulationRole.REFORM,
            policy=reform,
            options=options,
            region=region,
        ),
        requested_aggregates=aggregates,
    )


def _variables(plan: Stage12OutputPlan, entity: str) -> set[str]:
    entity_plan = next(item for item in plan.entities if item.entity == entity)
    return set(entity_plan.materialized_variables)


def _additional_variables(plan: Stage12OutputPlan, entity: str) -> set[str]:
    entity_plan = next(item for item in plan.entities if item.entity == entity)
    return set(entity_plan.additional_variables)


def _dataset_variables(plan: Stage12OutputPlan, entity: str) -> set[str]:
    entity_plan = next(item for item in plan.entities if item.entity == entity)
    return set(entity_plan.dataset_variables)


def test_us_plan_adds_budget_variables_to_the_country_defaults() -> None:
    plan = resolve_report_output_plan(_report())

    person_variables = _variables(plan, "person")
    assert {"person_id", "age"}.issubset(person_variables)
    assert {"federal_benefit_cost", "state_benefit_cost"}.issubset(person_variables)
    assert {"federal_benefit_cost", "state_benefit_cost"}.issubset(
        _additional_variables(plan, "person")
    )


def test_us_plans_hold_every_term_of_the_tax_figure() -> None:
    report = _report()

    for plan in (
        resolve_report_output_plan(report),
        resolve_simulation_output_plan(report.baseline),
    ):
        for entity, variable in US_TAX_TERMS:
            assert variable in _variables(plan, entity)


def _route_uk_area_regions(monkeypatch, *, routed: bool) -> None:
    monkeypatch.setattr(
        "policyengine_simulation_executor.uk_local_authority_metadata."
        "uk_area_regions_routed",
        lambda: routed,
    )


def test_uk_plan_uses_uk_defaults_without_us_budget_variables(monkeypatch) -> None:
    _route_uk_area_regions(monkeypatch, routed=False)
    plan = resolve_report_output_plan(_report("uk"))

    assert "benunit" in {entity.entity for entity in plan.entities}
    assert "tax_unit" not in {entity.entity for entity in plan.entities}
    assert "federal_benefit_cost" not in _variables(plan, "person")
    assert _dataset_variables(plan, "household") == {
        "constituency_code_oa",
        "la_code_oa",
        "region_code_oa",
        "source_household_id",
    }
    assert _dataset_variables(plan, "household").issubset(_variables(plan, "household"))


def test_uk_plan_adds_the_government_accounts_its_budget_totals(monkeypatch) -> None:
    _route_uk_area_regions(monkeypatch, routed=False)
    plan = resolve_report_output_plan(_report("uk"))

    # The UK budget totals gov_tax, which counts employer NI, and the terms of
    # its spending. policyengine's UK defaults hold household_tax and
    # household_benefits, so the rest is added.
    household = {"gov_tax", "other_public_spending_budget_change"}
    assert household.issubset(_variables(plan, "household"))
    assert household.issubset(_additional_variables(plan, "household"))
    assert {"lifetime_isa_bonus"}.issubset(_variables(plan, "person"))
    assert {"lifetime_isa_bonus"}.issubset(_additional_variables(plan, "person"))
    us_plan = resolve_report_output_plan(_report())
    assert "gov_tax" not in _variables(us_plan, "household")
    assert "lifetime_isa_bonus" not in _variables(us_plan, "person")


@pytest.mark.parametrize(
    ("region", "routed", "planned"),
    [
        ("uk", False, True),
        ("uk", True, False),
        ("country/wales", True, False),
        ("constituency/E14001063", True, True),
        ("local_authority/E06000063", True, True),
    ],
)
def test_uk_plan_copies_area_codes_unless_a_routed_national_report_lacks_them(
    monkeypatch, region: str, *, routed: bool, planned: bool
) -> None:
    _route_uk_area_regions(monkeypatch, routed=routed)

    plan = resolve_report_output_plan(_report("uk", region=region))

    assert _dataset_variables(plan, "household") == (
        {
            "constituency_code_oa",
            "la_code_oa",
            "region_code_oa",
            "source_household_id",
        }
        if planned
        else set()
    )


def test_uk_geographic_plan_copies_the_routed_dataset_columns(monkeypatch) -> None:
    from policyengine_simulation_executor import uk_local_authority_metadata

    _route_uk_area_regions(monkeypatch, routed=True)

    plan = resolve_report_output_plan(_report("uk", region="constituency/E14001063"))

    # Stage 12 copies exactly the columns a routed area dataset must carry.
    household = next(item for item in plan.entities if item.entity == "household")
    assert tuple(household.dataset_variables) == (
        uk_local_authority_metadata.UK_AREA_DATASET_COLUMNS
    )


def test_cliff_variables_are_conditional() -> None:
    without_cliffs = resolve_report_output_plan(_report())
    with_cliffs = resolve_report_output_plan(_report(include_cliffs=True))

    assert with_cliffs.requirements.include_cliff_impacts is True
    assert {"cliff_gap", "is_on_cliff", "is_adult"}.issubset(
        _additional_variables(with_cliffs, "person")
    )
    assert "cliff_gap" not in _additional_variables(without_cliffs, "person")


@pytest.mark.parametrize("country", ["us", "uk"])
def test_a_cliff_calculation_plans_the_cliff_columns_and_no_others_added(
    country,
) -> None:
    simulation = _simulation(country, SimulationRole.BASELINE)

    plan = resolve_cliff_output_plan(simulation)

    assert plan.country == country
    assert plan.requirements.include_cliff_impacts is True
    assert plan.requirements.labor_supply_response_active is False
    # Only the columns the cliff gap and share read are added to the defaults:
    # no labour-supply response or US budget columns.
    assert _additional_variables(plan, "person") == {
        "cliff_gap",
        "is_adult",
        "is_on_cliff",
    }
    assert {"person_id", "person_weight"}.issubset(_variables(plan, "person"))
    assert all(
        not entity.additional_variables
        for entity in plan.entities
        if entity.entity != "person"
    )
    assert all(not entity.dataset_variables for entity in plan.entities)


def test_a_cliff_plan_records_a_labour_supply_response_without_its_columns() -> None:
    simulation = _simulation(
        "us",
        SimulationRole.REFORM,
        policy={"gov.simulation.labor_supply_responses.elasticities.income": 0.1},
    )

    plan = resolve_cliff_output_plan(simulation)

    # The response changes the policy's net incomes, and so its cliffs; its
    # own columns aren't needed. The flag keeps the run's own split rule.
    assert plan.requirements.labor_supply_response_active is True
    assert "income_elasticity_lsr" not in _additional_variables(plan, "person")


def test_labor_supply_variables_are_shared_when_either_policy_activates_them() -> None:
    plan = resolve_report_output_plan(
        _report(
            reform={"gov.simulation.labor_supply_responses.elasticities.income": 0.1}
        )
    )

    assert plan.requirements.labor_supply_response_active is True
    assert {
        "income_elasticity_lsr",
        "substitution_elasticity_lsr",
        "weekly_hours_worked_behavioural_response_income_elasticity",
        "weekly_hours_worked_behavioural_response_substitution_elasticity",
    }.issubset(_additional_variables(plan, "person"))


def test_unrelated_policy_does_not_activate_labor_supply_outputs() -> None:
    plan = resolve_report_output_plan(
        _report(reform={"gov.irs.credits.ctc.amount.base[0].amount": 3_000})
    )

    assert plan.requirements.labor_supply_response_active is False
    assert "income_elasticity_lsr" not in _additional_variables(plan, "person")


def test_planning_is_deterministic_and_never_ensures_a_simulation(monkeypatch) -> None:
    def reject_ensure(_simulation):
        msg = "output planning must not execute a simulation"
        raise AssertionError(msg)

    monkeypatch.setattr(Simulation, "ensure", reject_ensure)

    first = resolve_report_output_plan(_report(include_cliffs=True))
    second = resolve_report_output_plan(_report(include_cliffs=True))

    assert first == second


def test_output_planning_records_each_expensive_substage() -> None:
    observed: list[tuple[Stage, dict[str, object]]] = []

    @contextmanager
    def record_stage(stage: Stage, attributes):
        observed.append((stage, dict(attributes or {})))
        yield

    resolve_report_output_plan(_report(), stage_scope=record_stage)

    assert observed == [
        (Stage.STAGE12_COUNTRY_MODEL_LOAD, {"country": "us"}),
        (Stage.STAGE12_OUTPUT_CONFIGURATION, {"country": "us"}),
        (Stage.STAGE12_OUTPUT_VARIABLE_RESOLUTION, {"country": "us"}),
    ]


def test_incomplete_aggregate_profile_is_rejected_before_dispatch() -> None:
    with pytest.raises(ValueError, match="complete aggregate profile"):
        resolve_report_output_plan(_report(aggregates=(ReportAggregate.BUDGET,)))


def test_apply_and_validate_output_plan_reject_missing_materialized_columns() -> None:
    from policyengine.tax_benefit_models import us

    plan = resolve_report_output_plan(_report())
    simulation = Simulation.model_construct(
        policy={},
        dynamic=None,
        dataset=None,
        scoping_strategy=None,
        extra_variables={},
        tax_benefit_model_version=us.model,
        output_dataset=None,
    )

    apply_output_plan(simulation, plan)
    resolved = us.model.resolve_entity_variables(simulation)
    person_plan = next(entity for entity in plan.entities if entity.entity == "person")
    assert set(person_plan.additional_variables).issubset(
        set(resolved[person_plan.entity])
    )

    frames = {
        entity.entity: pd.DataFrame(
            {variable: [0] for variable in entity.materialized_variables}
        )
        for entity in plan.entities
    }
    validate_output_frames(frames, plan)
    frames["person"] = frames["person"].drop(columns=["federal_benefit_cost"])
    with pytest.raises(ValueError, match="federal_benefit_cost"):
        validate_output_frames(frames, plan)


@pytest.mark.parametrize(
    "missing",
    ["constituency_code_oa", "la_code_oa", "region_code_oa", "source_household_id"],
)
def test_uk_output_validation_requires_geographic_dataset_columns(
    monkeypatch,
    missing: str,
) -> None:
    from policyengine.tax_benefit_models import uk

    _route_uk_area_regions(monkeypatch, routed=False)
    plan = resolve_report_output_plan(_report("uk"))
    simulation = Simulation.model_construct(
        policy={},
        dynamic=None,
        dataset=None,
        scoping_strategy=None,
        extra_variables={},
        tax_benefit_model_version=uk.model,
        output_dataset=None,
    )

    # Dataset variables are copied by the country model rather than calculated,
    # so applying the plan must not try to add them to ``extra_variables``.
    apply_output_plan(simulation, plan)
    assert not _dataset_variables(plan, "household").intersection(
        simulation.extra_variables.get("household", ())
    )

    frames = {
        entity.entity: pd.DataFrame(
            {variable: [0] for variable in entity.materialized_variables}
        )
        for entity in plan.entities
    }
    validate_output_frames(frames, plan)
    frames["household"] = frames["household"].drop(columns=[missing])

    with pytest.raises(ValueError, match=missing):
        validate_output_frames(frames, plan)


def _self_comparison(simulation: SimulationExecutionInput) -> ReportExecutionInput:
    """Return the report that compares ``simulation`` with itself."""
    return ReportExecutionInput(
        evaluation_id=EVALUATION_ID,
        baseline=simulation.model_copy(
            update={
                "role": SimulationRole.BASELINE,
                "simulation_execution_id": UUID("00000000-0000-0000-0000-000000000002"),
            }
        ),
        reform=simulation.model_copy(
            update={
                "role": SimulationRole.REFORM,
                "simulation_execution_id": UUID("00000000-0000-0000-0000-000000000003"),
            }
        ),
        requested_aggregates=tuple(ReportAggregate),
    )


@pytest.mark.parametrize(
    ("policy", "options"),
    [
        ({}, {}),
        ({"gov.irs.credits.ctc.amount.base[0].amount": 3_000}, {}),
        ({}, {"include_cliffs": True}),
    ],
    ids=["current-law", "reform", "cliffs"],
)
def test_a_simulation_planned_alone_stores_its_self_comparisons_columns(
    policy, options
) -> None:
    standalone = _simulation(
        "us", SimulationRole.STANDALONE, policy=policy, options=options
    )

    plan = resolve_simulation_output_plan(standalone)

    # Its stored plan: the self-comparison's columns without the cliff
    # columns, which no shared run stores, and with the two inputs the US
    # labour-supply output reads from either side.
    self_comparison = resolve_report_output_plan(_self_comparison(standalone))
    expected = _variables(self_comparison, "person") - {
        "cliff_gap",
        "is_on_cliff",
    } | {"self_employment_income", "weekly_hours_worked"}
    assert _variables(plan, "person") == expected
    assert _variables(plan, "household") == _variables(self_comparison, "household")
    assert plan.requirements.include_cliff_impacts is False


# The dataset a routing release assigns to UK constituency and local-authority
# regions, which a UK-wide or nation simulation may also be calculated on.
UK_LOCAL_AREA_DATASET = "microcosm_uk_2024_25_dense"


def _route_uk_area_regions_to_the_local_area_dataset(monkeypatch) -> None:
    """Make the installed release route UK area regions to ``UK_LOCAL_AREA_DATASET``."""
    from policyengine_simulation_executor.stage12_runtime import local_area_datasets

    _route_uk_area_regions(monkeypatch, routed=True)
    monkeypatch.setattr(local_area_datasets, "uk_area_regions_routed", lambda: True)
    monkeypatch.setattr(
        local_area_datasets,
        "routed_uk_area_dataset_name",
        lambda: UK_LOCAL_AREA_DATASET,
    )


def _on_dataset(
    simulation: SimulationExecutionInput, dataset_name: str
) -> SimulationExecutionInput:
    """Return ``simulation`` with its provenance naming the dataset ``dataset_name``."""
    dataset = simulation.bundle.dataset.model_copy(
        update={
            "identity": dataset_name,
            "uri": f"hf://policyengine/data/{dataset_name}.h5@revision",
        }
    )
    return simulation.model_copy(
        update={"bundle": simulation.bundle.model_copy(update={"dataset": dataset})}
    )


@pytest.mark.parametrize(
    ("region", "dataset_name", "copies_area_columns"),
    [
        ("uk", UK_LOCAL_AREA_DATASET, True),
        ("country/wales", UK_LOCAL_AREA_DATASET, True),
        ("uk", "populace_uk_2023", False),
        ("country/wales", "populace_uk_2023", False),
    ],
    ids=["uk-local-area", "wales-local-area", "uk-national", "wales-national"],
)
def test_a_uk_simulation_planned_alone_copies_area_columns_on_the_local_area_dataset(
    monkeypatch, region: str, dataset_name: str, *, copies_area_columns: bool
) -> None:
    from policyengine_simulation_executor import uk_local_authority_metadata

    _route_uk_area_regions_to_the_local_area_dataset(monkeypatch)
    standalone = _on_dataset(
        _simulation("uk", SimulationRole.STANDALONE, region=region), dataset_name
    )

    plan = resolve_simulation_output_plan(standalone)

    # A local-area report reading this run's file needs the area columns.
    household = next(item for item in plan.entities if item.entity == "household")
    assert household.dataset_variables == (
        uk_local_authority_metadata.UK_AREA_DATASET_COLUMNS
        if copies_area_columns
        else ()
    )


def test_a_uk_wide_report_on_the_local_area_dataset_plans_its_full_results(
    monkeypatch,
) -> None:
    # It returns its full results, cliffs included when asked, and its areas.
    from policyengine_simulation_executor import uk_local_authority_metadata

    _route_uk_area_regions_to_the_local_area_dataset(monkeypatch)
    national = _report("uk", region="uk", include_cliffs=True)
    report = national.model_copy(
        update={
            "baseline": _on_dataset(national.baseline, UK_LOCAL_AREA_DATASET),
            "reform": _on_dataset(national.reform, UK_LOCAL_AREA_DATASET),
        }
    )

    plan = resolve_report_output_plan(report)

    assert plan.requirements.aggregates == tuple(ReportAggregate)
    assert plan.requirements.include_cliff_impacts is True
    assert {"cliff_gap", "is_on_cliff"}.issubset(_additional_variables(plan, "person"))
    assert _dataset_variables(plan, "household") == set(
        uk_local_authority_metadata.UK_AREA_DATASET_COLUMNS
    )
