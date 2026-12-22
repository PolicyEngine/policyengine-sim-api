"""Tests for the area results of a UK-wide report on the local-area dataset."""

from __future__ import annotations

import copy
from typing import Any

import pandas as pd
import pytest
from fake_report_runs import REPORT_RUN_IDS
from fake_stores import FakeArtifacts
from fixtures.macro_output import CURRENT_SINGLE_YEAR_MACRO_RESULT
from policyengine_simulation_contract.run_contracts import (
    AggregateReportArtifactPayload,
    ReportExecutionInput,
)
from policyengine_simulation_executor import (
    simulation_output_builder,
    simulation_output_geographic,
)
from policyengine_simulation_executor.run_execution import (
    RetainedSimulationOutput,
    build_aggregate_report,
    local_area_datasets,
)
from policyengine_simulation_executor.simulation_output_builder import (
    SimulationOutputBuilder,
)
from policyengine_simulation_executor.simulation_output_geographic import (
    UKAreaIncomeChange,
    UKGeographyDisclosureOutput,
)
from policyengine_simulation_persistence import WithheldAreaCode
from policyengine_simulation_persistence.worker_stores.report_run_results import (
    report_run_result,
)
from run_execution_support import bundle_provenance, report_execution_input

NATIONAL_DATASET = "microcosm_uk_2024_25"
LOCAL_AREA_DATASET = "microcosm_uk_2024_25_dense"
UK_REFORM = {
    "gov.hmrc.income_tax.charges.CB_HITC.phase_out_start": {
        "2026-01-01.2100-12-31": 70_000
    }
}
PUBLISHED = UKAreaIncomeChange(
    tier="reported",
    average=-10.0,
    average_lower=-12.0,
    average_upper=-8.0,
    relative=-0.0003,
    relative_lower=-0.0004,
    relative_upper=-0.0002,
    population=41_000.0,
)
# Two constituencies and two authorities estimated; one of each published.
DISCLOSURE = UKGeographyDisclosureOutput(
    areas={
        "constituency": {"E14001063": PUBLISHED},
        "local_authority": {"E06000063": PUBLISHED},
    },
    estimated={
        "constituency": frozenset({"E14001063", "W07000081"}),
        "local_authority": frozenset({"E06000063", "W06000015", "E06000064"}),
    },
)


def _route_uk_area_regions(monkeypatch) -> None:
    """Make the installed release route UK area regions to the local-area dataset."""
    monkeypatch.setattr(
        "policyengine_simulation_executor.uk_local_authority_metadata."
        "uk_area_regions_routed",
        lambda: True,
    )
    monkeypatch.setattr(local_area_datasets, "uk_area_regions_routed", lambda: True)
    monkeypatch.setattr(
        local_area_datasets, "routed_uk_area_dataset_name", lambda: LOCAL_AREA_DATASET
    )


def _uk_report(*, region: str, dataset: str) -> ReportExecutionInput:
    """Return a UK report whose two simulations are on ``dataset``."""
    provenance = bundle_provenance()
    bundle = provenance.model_copy(
        update={
            "country_package_name": "policyengine-uk",
            "country_package_version": "2.174.1",
            "dataset": provenance.dataset.model_copy(
                update={
                    "identity": dataset,
                    "uri": f"hf://policyengine/microcosm-uk/{dataset}.h5@revision",
                }
            ),
        }
    )
    payload = report_execution_input().model_dump(mode="json")
    for role, policy in (("baseline", {}), ("reform", UK_REFORM)):
        payload[role].update(
            {
                "policy": policy,
                "geography": {"country": "uk", "region": region},
                "bundle": bundle.model_dump(mode="json"),
                "population": {
                    "kind": "dataset",
                    "artifact": {
                        "uri": bundle.dataset.uri,
                        "media_type": "application/x-hdf5",
                        "content_sha256": "a" * 64,
                    },
                },
            }
        )
    return ReportExecutionInput.model_validate(payload)


class _CapturingBuilder:
    """Stands in for the output builder: records its fields, lists codes."""

    built: dict[str, Any]

    def __init__(self, **values: Any) -> None:
        type(self).built = values

    def serialize(self) -> dict[str, Any]:
        return {"constituency_impact": [], "local_authority_impact": []}

    def uk_withheld_area_codes(self) -> dict[str, list[str]]:
        return {
            "constituency": ["W07000081"],
            "local_authority": ["E06000064", "W06000015"],
        }


def _aggregate(monkeypatch, report: ReportExecutionInput) -> dict[str, Any]:
    monkeypatch.setattr(
        simulation_output_builder, "SimulationOutputBuilder", _CapturingBuilder
    )
    frames = {
        entity: pd.DataFrame({f"{entity}_id": [1]})
        for entity in ("person", "benunit", "household")
    }
    artifacts = FakeArtifacts()
    return build_aggregate_report(
        report=report,
        baseline=RetainedSimulationOutput(
            frames, artifacts.add_simulation(report.baseline)
        ),
        reform=RetainedSimulationOutput(
            frames, artifacts.add_simulation(report.reform)
        ),
    )["result"]


@pytest.mark.parametrize("region", ["uk", "country/wales"])
def test_a_uk_wide_or_nation_report_on_the_local_area_dataset_gets_its_areas(
    monkeypatch, region: str
) -> None:
    _route_uk_area_regions(monkeypatch)

    result = _aggregate(
        monkeypatch, _uk_report(region=region, dataset=LOCAL_AREA_DATASET)
    )

    assert _CapturingBuilder.built["omit_uk_area_breakdowns"] is False
    assert result["constituency_withheld_codes"] == ["W07000081"]
    assert result["local_authority_withheld_codes"] == ["E06000064", "W06000015"]


def test_a_uk_wide_report_on_the_national_dataset_still_leaves_its_areas_out(
    monkeypatch,
) -> None:
    _route_uk_area_regions(monkeypatch)

    result = _aggregate(monkeypatch, _uk_report(region="uk", dataset=NATIONAL_DATASET))

    assert _CapturingBuilder.built["omit_uk_area_breakdowns"] is True
    assert "constituency_withheld_codes" not in result
    assert "local_authority_withheld_codes" not in result


@pytest.mark.parametrize(
    "region", ["constituency/E14001063", "local_authority/E06000063"]
)
def test_an_area_report_keeps_its_area_and_lists_no_withheld_codes(
    monkeypatch, region: str
) -> None:
    # Its result, and its comparison with production, stay as they are.
    _route_uk_area_regions(monkeypatch)

    result = _aggregate(
        monkeypatch, _uk_report(region=region, dataset=LOCAL_AREA_DATASET)
    )

    assert _CapturingBuilder.built["omit_uk_area_breakdowns"] is False
    assert "constituency_withheld_codes" not in result


@pytest.mark.parametrize(
    "region", ["constituency/E14001063", "local_authority/E06000063"]
)
def test_an_area_report_is_labelled_with_the_releases_data_version(
    monkeypatch, region: str
) -> None:
    # As API v1's calculation labels it, although both load the local-area
    # dataset.
    from policyengine_simulation_executor.release_bundle import (
        get_country_release_bundle,
    )

    _route_uk_area_regions(monkeypatch)
    report = _uk_report(region=region, dataset=LOCAL_AREA_DATASET)
    release_data_version = get_country_release_bundle("uk").data_version
    assert release_data_version != report.baseline.bundle.dataset.artifact_revision

    _aggregate(monkeypatch, report)

    assert _CapturingBuilder.built["resolved_data_version"] == release_data_version


@pytest.mark.parametrize("region", ["uk", "country/wales"])
def test_a_uk_wide_or_nation_report_on_the_local_area_dataset_keeps_its_revision(
    monkeypatch, region: str
) -> None:
    # As API v1's local-area breakdown run labels the same dataset.
    _route_uk_area_regions(monkeypatch)
    report = _uk_report(region=region, dataset=LOCAL_AREA_DATASET)

    _aggregate(monkeypatch, report)

    assert _CapturingBuilder.built["resolved_data_version"] == (
        report.baseline.bundle.dataset.artifact_revision
    )


def test_the_builder_lists_each_levels_withheld_codes_from_one_disclosure_pass(
    monkeypatch,
) -> None:
    passes = []

    def disclose(*_args, **_kwargs) -> UKGeographyDisclosureOutput:
        passes.append(1)
        return DISCLOSURE

    monkeypatch.setattr(
        simulation_output_geographic, "compute_uk_geography_disclosure_output", disclose
    )
    builder = SimulationOutputBuilder(
        country="uk",
        simulation_params={"time_period": "2026"},
        country_module=None,
        dataset=None,
        baseline=None,
        reform=None,
    )

    assert builder.uk_withheld_area_codes() == {
        "constituency": ["W07000081"],
        "local_authority": ["E06000064", "W06000015"],
    }
    # The codes come from the disclosure pass the area results use.
    builder.uk_withheld_area_codes()
    assert len(passes) == 1


def test_a_builder_outside_the_uk_lists_no_withheld_codes() -> None:
    builder = SimulationOutputBuilder(
        country="us",
        simulation_params={},
        country_module=None,
        dataset=None,
        baseline=None,
        reform=None,
    )

    assert builder.uk_withheld_area_codes() is None


class _FullOutputBuilder(_CapturingBuilder):
    """Stands in for the output builder with a complete economy output."""

    def serialize(self) -> dict[str, Any]:
        output = copy.deepcopy(CURRENT_SINGLE_YEAR_MACRO_RESULT)
        # A UK result: its areas, and no congressional districts.
        output.update(
            congressional_district_impact=None,
            constituency_impact=[],
            local_authority_impact=[],
        )
        return output


def test_a_local_area_aggregate_is_stored_with_its_withheld_codes(monkeypatch) -> None:
    _route_uk_area_regions(monkeypatch)
    monkeypatch.setattr(
        simulation_output_builder, "SimulationOutputBuilder", _FullOutputBuilder
    )
    report = _uk_report(region="uk", dataset=LOCAL_AREA_DATASET)
    frames = {
        entity: pd.DataFrame({f"{entity}_id": [1]})
        for entity in ("person", "benunit", "household")
    }
    artifacts = FakeArtifacts()
    aggregate = build_aggregate_report(
        report=report,
        baseline=RetainedSimulationOutput(
            frames, artifacts.add_simulation(report.baseline)
        ),
        reform=RetainedSimulationOutput(
            frames, artifacts.add_simulation(report.reform)
        ),
    )

    # The coordinator validates the aggregate, then stores its result.
    result = AggregateReportArtifactPayload.model_validate(aggregate).result
    stored = report_run_result(result, run_ids=REPORT_RUN_IDS, country="uk")
    (withheld,) = [rows for rows in stored.rows if rows.model is WithheldAreaCode]
    assert [(row["area_type"], row["code"]) for row in withheld.rows] == [
        ("constituency", "W07000081"),
        ("local_authority", "E06000064"),
        ("local_authority", "W06000015"),
    ]


class _AreaBuilder(_CapturingBuilder):
    """Stands in for an output builder with given published and withheld areas."""

    published: dict[str, list[dict[str, Any]]]
    withheld: dict[str, list[str]]

    def serialize(self) -> dict[str, Any]:
        return {f"{level}_impact": records for level, records in self.published.items()}

    def uk_withheld_area_codes(self) -> dict[str, list[str]]:
        return self.withheld


def _aggregate_wales(monkeypatch) -> dict[str, Any]:
    monkeypatch.setattr(
        simulation_output_builder, "SimulationOutputBuilder", _AreaBuilder
    )
    report = _uk_report(region="country/wales", dataset=LOCAL_AREA_DATASET)
    frames = {
        entity: pd.DataFrame({f"{entity}_id": [1]})
        for entity in ("person", "benunit", "household")
    }
    artifacts = FakeArtifacts()
    return build_aggregate_report(
        report=report,
        baseline=RetainedSimulationOutput(
            frames, artifacts.add_simulation(report.baseline)
        ),
        reform=RetainedSimulationOutput(
            frames, artifacts.add_simulation(report.reform)
        ),
    )["result"]


@pytest.mark.parametrize("level", ["constituency", "local_authority"])
def test_a_local_area_report_that_estimated_no_area_of_a_level_fails(
    monkeypatch, level: str
) -> None:
    # A succeeded run then proves each level's area or withheld-code rows
    # exist, which a staging check reading only the run's status relies on.
    _route_uk_area_regions(monkeypatch)
    monkeypatch.setattr(
        _AreaBuilder,
        "published",
        {"constituency": [], "local_authority": []},
        raising=False,
    )
    monkeypatch.setattr(
        _AreaBuilder,
        "withheld",
        {"constituency": ["W07000081"], "local_authority": ["W06000015"], level: []},
        raising=False,
    )

    with pytest.raises(ValueError, match=f"estimated no {level} area"):
        _aggregate_wales(monkeypatch)


def test_a_local_area_report_with_every_area_of_a_level_published_succeeds(
    monkeypatch,
) -> None:
    # Disclosure control may withhold nothing at a level, likely for a
    # nation's few local authorities.
    _route_uk_area_regions(monkeypatch)
    published = {"local_authority_code": "W06000015", "local_authority_name": "Cardiff"}
    monkeypatch.setattr(
        _AreaBuilder,
        "published",
        {"constituency": [], "local_authority": [published]},
        raising=False,
    )
    monkeypatch.setattr(
        _AreaBuilder,
        "withheld",
        {"constituency": ["W07000081"], "local_authority": []},
        raising=False,
    )

    result = _aggregate_wales(monkeypatch)

    assert result["local_authority_impact"] == [published]
    assert result["local_authority_withheld_codes"] == []


# Twelve households, numbered in file order from 1. Two share an income and
# three a wealth; some have negative or zero income or wealth.
_SPLIT_SIZES = [2, 1, 3, 1, 4, 2, 1, 2, 3, 1, 2, 1]
_SPLIT_WEIGHTS = [120.0, 300.5, 80.0, 410.0, 95.25, 150.0]
_SPLIT_WEIGHTS += [220.0, 60.0, 175.0, 330.0, 90.0, 140.0]
_SPLIT_INCOMES = [18_000.0, 0.0, 42_500.5, 9_000.0, 27_000.0, 61_000.0]
_SPLIT_INCOMES += [27_000.0, -1_500.0, 33_250.0, 14_400.0, 88_000.0, 21_750.0]
_SPLIT_INCOMES_AFTER_HOUSING = [12_500.0, -2_000.0, 35_000.0, 4_000.0, 20_500.0]
_SPLIT_INCOMES_AFTER_HOUSING += [52_000.0, 21_000.0, -3_500.0, 26_000.0, 8_800.0]
_SPLIT_INCOMES_AFTER_HOUSING += [79_000.0, 15_250.0]
_SPLIT_WEALTH = [55_000.0, -4_000.0, 310_000.0, 12_000.0, 120_000.0, 120_000.0]
_SPLIT_WEALTH += [450_000.0, 0.0, 120_000.0, 12_000.0, 900_000.0, 33_000.0]
# The columns the UK model calculates over every household of a simulation.
_POPULATION_COLUMNS = (
    "household_income_decile",
    "household_wealth_decile",
    "in_relative_poverty_bhc",
    "in_relative_poverty_ahc",
)
_STORED_HOUSEHOLD_COLUMNS = (
    "household_id",
    "household_weight",
    "household_count_people",
    "equiv_hbai_household_net_income",
    "equiv_hbai_household_net_income_ahc",
    "total_wealth",
    *_POPULATION_COLUMNS,
)


def _uk_model_households(indices: range) -> pd.DataFrame:
    """Return the household table the UK model calculates for these households.

    One simulation of just the households at ``indices``, as a part's
    simulation holds only its own households.
    """
    from policyengine_uk import Simulation

    year = report_execution_input().baseline.year
    members = {
        index: [f"person_{index}_{person}" for person in range(_SPLIT_SIZES[index])]
        for index in indices
    }
    model = Simulation(
        situation={
            "people": {
                person: {"age": {year: 40}}
                for people in members.values()
                for person in people
            },
            "benunits": {
                f"benunit_{index}": {"members": people}
                for index, people in members.items()
            },
            "households": {
                f"household_{index}": {
                    "members": people,
                    "household_id": {year: index + 1},
                    "household_weight": {year: _SPLIT_WEIGHTS[index]},
                    "equiv_hbai_household_net_income": {year: _SPLIT_INCOMES[index]},
                    "equiv_hbai_household_net_income_ahc": {
                        year: _SPLIT_INCOMES_AFTER_HOUSING[index]
                    },
                    "total_wealth": {year: _SPLIT_WEALTH[index]},
                }
                for index, people in members.items()
            },
        }
    )
    return pd.DataFrame(
        {column: model.calculate(column, year) for column in _STORED_HOUSEHOLD_COLUMNS}
    )


@pytest.mark.filterwarnings("ignore:Accessing .values on a MicroSeries")
def test_uk_recalculation_matches_one_simulation(monkeypatch) -> None:
    # The same households calculated in one simulation, and as two parts
    # whose tables are joined in part order (odd-numbered households first),
    # as a split UK-wide run's merge joins them.
    _route_uk_area_regions(monkeypatch)
    whole = _uk_model_households(range(12))
    joined = pd.concat(
        [_uk_model_households(range(0, 12, 2)), _uk_model_households(range(1, 12, 2))],
        ignore_index=True,
    )
    joined_in_file_order = joined.sort_values("household_id", ignore_index=True)
    for column in _POPULATION_COLUMNS:
        # Each part's model calculated these over its own households only.
        assert joined_in_file_order[column].tolist() != whole[column].tolist()
    monkeypatch.setattr(
        simulation_output_builder, "SimulationOutputBuilder", _CapturingBuilder
    )
    report = _uk_report(region="uk", dataset=NATIONAL_DATASET)
    frames = {
        "person": pd.DataFrame({"person_id": [1]}),
        "benunit": pd.DataFrame({"benunit_id": [1]}),
        "household": joined,
    }
    stored = joined.copy()
    artifacts = FakeArtifacts()

    build_aggregate_report(
        report=report,
        baseline=RetainedSimulationOutput(
            frames, artifacts.add_simulation(report.baseline)
        ),
        reform=RetainedSimulationOutput(
            frames, artifacts.add_simulation(report.reform)
        ),
    )

    for role in ("baseline", "reform"):
        reported = (
            _CapturingBuilder.built[role]
            .output_dataset.data.household.sort_values("household_id")
            .reset_index(drop=True)
        )
        for column in _POPULATION_COLUMNS:
            assert reported[column].tolist() == whole[column].tolist(), column
            assert reported[column].dtype == whole[column].dtype, column
    # The stored tables are another report's too.
    pd.testing.assert_frame_equal(frames["household"], stored)
