"""Tests for the aggregate report a Stage 12 coordinator builds and records."""

from __future__ import annotations

from types import SimpleNamespace

import pandas as pd
import pytest
from fixtures.macro_output import CURRENT_SINGLE_YEAR_MACRO_RESULT
from policyengine_simulation_contract.macro_output import SingleYearMacroOutput
from policyengine_simulation_contract.stage12_execution import (
    AggregateReportArtifactPayload,
    ReportExecutionInput,
    SimulationRole,
)
from policyengine_simulation_executor.stage12_runtime import (
    RetainedSimulationOutput,
    SimulationWorkerDependencies,
    _build_spm_result,
    build_aggregate_report,
    run_single_simulation,
)
from policyengine_stage12_persistence import RunStatus
from stage12_fake_report_runs import (
    BASELINE_RUN_ID,
    FakeReportRuns,
    report_run_planned_simulation,
    simulation_run_context,
)
from stage12_fake_stores import FakeArtifacts, simulation_frames
from stage12_runtime_support import (
    EVALUATION_ID,
    UK_LOCAL_AREA_REVISION,
    UK_RELEASE_DATA_VERSION,
    bundle_provenance,
    install_uk_release_bundle,
    report_execution_input,
    spm_calculation_provenance,
)

# The installed release's data version, which differs from the default
# dataset's revision: since policyengine.py 6.20.0 the US revision is a Hugging
# Face commit, while the release keeps its version name.
RELEASE_DATA_VERSION = "populace-us-2024-release"


def _install_release_bundle(monkeypatch) -> None:
    """Stand in for the installed US release, whose default is the fixture's dataset."""
    from policyengine_simulation_executor import release_bundle

    installed = SimpleNamespace(
        default_dataset=bundle_provenance().dataset.identity,
        data_version=RELEASE_DATA_VERSION,
    )
    monkeypatch.setattr(
        release_bundle, "get_country_release_bundle", lambda _country: installed
    )


def test_aggregate_combines_detached_spm_receipts() -> None:
    provenance = spm_calculation_provenance()

    report = report_execution_input()
    report = report.model_copy(
        update={
            "baseline": report.baseline.model_copy(
                update={"options": {"spm": {"scenario": "official"}}}
            ),
            "reform": report.reform.model_copy(
                update={"options": {"spm": {"scenario": "official"}}}
            ),
        }
    )
    baseline = (
        FakeArtifacts()
        .add_simulation(report.baseline)
        .model_copy(update={"calculation_provenance": provenance})
    )
    reform = (
        FakeArtifacts()
        .add_simulation(report.reform)
        .model_copy(update={"calculation_provenance": provenance})
    )

    result = _build_spm_result(
        report=report,
        baseline_descriptor=baseline,
        reform_descriptor=reform,
    )

    assert "spm_config" not in result
    assert result["spm_provenance"]["baseline"]["execution_count"] == 1
    assert result["spm_provenance"]["reform"]["execution_count"] == 1
    assert result["spm_provenance"]["baseline"]["receipt"]["scenario"] == "official"


def test_aggregate_stand_ins_preserve_policy_and_cliff_options(monkeypatch) -> None:
    from policyengine.outputs import labor_supply_response_is_active
    from policyengine_simulation_executor import simulation_output_builder

    report = report_execution_input()
    options = {"include_cliffs": True}
    report = report.model_copy(
        update={
            "baseline": report.baseline.model_copy(update={"options": options}),
            "reform": report.reform.model_copy(
                update={
                    "options": options,
                    "policy": {
                        "gov.simulation.labor_supply_responses.elasticities.income": 0.1
                    },
                }
            ),
        }
    )
    frames = {
        entity: pd.DataFrame({f"{entity}_id": [1]})
        for entity in (
            "person",
            "marital_unit",
            "family",
            "spm_unit",
            "tax_unit",
            "household",
        )
    }
    observed = {}

    class CapturingBuilder:
        def __init__(self, **values):
            observed.update(values)

        def serialize(self):
            return {"captured": True}

    monkeypatch.setattr(
        simulation_output_builder,
        "SimulationOutputBuilder",
        CapturingBuilder,
    )
    artifacts = FakeArtifacts()

    result = build_aggregate_report(
        report=report,
        baseline=RetainedSimulationOutput(
            frames, artifacts.add_simulation(report.baseline)
        ),
        reform=RetainedSimulationOutput(
            frames, artifacts.add_simulation(report.reform)
        ),
    )

    assert result["result"] == {"captured": True}
    assert observed["simulation_params"]["include_cliffs"] is True
    assert observed["uk_local_authority_metadata"] is None
    assert labor_supply_response_is_active(
        observed["baseline"],
        observed["reform"],
        country_code="us",
    )


def test_aggregate_stand_ins_keep_bounded_policy_end_dates(monkeypatch) -> None:
    from datetime import datetime

    from policyengine_simulation_executor import simulation_output_builder

    path = "gov.simulation.labor_supply_responses.elasticities.income"
    report = report_execution_input()
    report = report.model_copy(
        update={
            "baseline": report.baseline.model_copy(
                update={"policy": {path: {"2026-01-01.2026-12-31": 0.05}}}
            ),
            "reform": report.reform.model_copy(
                update={"policy": {path: {"2026-01-01.2027-12-31": 0.1}}}
            ),
        }
    )
    frames = {
        entity: pd.DataFrame({f"{entity}_id": [1]})
        for entity in (
            "person",
            "marital_unit",
            "family",
            "spm_unit",
            "tax_unit",
            "household",
        )
    }
    observed = {}

    class CapturingBuilder:
        def __init__(self, **values):
            observed.update(values)

        def serialize(self):
            return {"captured": True}

    monkeypatch.setattr(
        simulation_output_builder, "SimulationOutputBuilder", CapturingBuilder
    )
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

    for role, stop in (("baseline", "2026-12-31"), ("reform", "2027-12-31")):
        (value,) = observed[role].policy.parameter_values
        assert value.end_date == datetime.strptime(stop, "%Y-%m-%d"), role


def _us_report(*, region: str) -> ReportExecutionInput:
    """Return a US report on ``region`` whose two sides are both current law."""
    report = report_execution_input()
    geography = report.baseline.geography.model_copy(update={"region": region})
    return report.model_copy(
        update={
            "baseline": report.baseline.model_copy(update={"geography": geography}),
            "reform": report.reform.model_copy(
                update={"geography": geography, "policy": {}}
            ),
        }
    )


def _reported_income_tenths(
    monkeypatch,
    *,
    report: ReportExecutionInput,
    households: dict[SimulationRole, pd.DataFrame],
) -> dict[SimulationRole, list[int]]:
    """Return each side's ``household_income_decile`` as the report builder reads it."""
    from policyengine_simulation_executor import simulation_output_builder

    _install_release_bundle(monkeypatch)
    group_entities = {
        "us": ("marital_unit", "family", "spm_unit", "tax_unit"),
        "uk": ("benunit",),
    }[report.baseline.geography.country]
    other_entities = {
        entity: pd.DataFrame({f"{entity}_id": [1]})
        for entity in ("person", *group_entities)
    }
    observed = {}

    class CapturingBuilder:
        def __init__(self, **values):
            observed.update(values)

        def serialize(self):
            return {}

    monkeypatch.setattr(
        simulation_output_builder, "SimulationOutputBuilder", CapturingBuilder
    )
    artifacts = FakeArtifacts()
    retained = {
        role: RetainedSimulationOutput(
            {**other_entities, "household": households[role]},
            artifacts.add_simulation(side),
        )
        for role, side in (
            (SimulationRole.BASELINE, report.baseline),
            (SimulationRole.REFORM, report.reform),
        )
    }

    build_aggregate_report(
        report=report,
        baseline=retained[SimulationRole.BASELINE],
        reform=retained[SimulationRole.REFORM],
    )

    return {
        role: observed[role.value]
        .output_dataset.data.household["household_income_decile"]
        .tolist()
        for role in households
    }


def _two_part_households(
    incomes: list[float], *, tenths_within_parts: list[int]
) -> pd.DataFrame:
    """Return seven households joined from two parts, the first four from one.

    Weighted by household weight and size they stand for 8, 10, 15, 10, 4, 20
    and 33 people, 100 in all.
    """
    return pd.DataFrame(
        {
            "household_id": [1, 2, 3, 4, 5, 6, 7],
            "household_weight": [4.0, 10.0, 5.0, 10.0, 4.0, 10.0, 11.0],
            "household_count_people": [2, 1, 3, 1, 1, 2, 3],
            "household_net_income": incomes,
            "household_income_decile": tenths_within_parts,
        }
    )


def test_a_whole_us_report_ranks_income_tenths_over_the_country(monkeypatch) -> None:
    # Each part's household with a negative income is in no tenth (-1), and its
    # highest income is in the part's own tenth of 10.
    stored = {
        SimulationRole.BASELINE: [-1, 5, 8, 10, 1, 5, 10],
        SimulationRole.REFORM: [-1, 10, 6, 8, 1, 5, 10],
    }
    households = {
        SimulationRole.BASELINE: _two_part_households(
            [-500.0, 10_000.0, 20_000.0, 30_000.0, 15_000.0, 40_000.0, 50_000.0],
            tenths_within_parts=stored[SimulationRole.BASELINE],
        ),
        # The reform moves the second household from $10,000 to $45,000.
        SimulationRole.REFORM: _two_part_households(
            [-500.0, 45_000.0, 20_000.0, 30_000.0, 15_000.0, 40_000.0, 50_000.0],
            tenths_within_parts=stored[SimulationRole.REFORM],
        ),
    }

    whole_us = _reported_income_tenths(
        monkeypatch, report=_us_report(region="us"), households=households
    )
    one_state = _reported_income_tenths(
        monkeypatch, report=_us_report(region="state/ca"), households=households
    )

    # The people in households with the same or a lower income, of 100, put a
    # household in its tenth. In the baseline these are 8, 18, 37, 47, 22, 67
    # and 100 people, and in the reform 8, 67, 27, 37, 12, 57 and 100.
    assert whole_us == {
        SimulationRole.BASELINE: [-1, 2, 4, 5, 3, 7, 10],
        SimulationRole.REFORM: [-1, 7, 3, 4, 2, 6, 10],
    }
    assert one_state == stored
    # The stored tables are another report's too.
    for role, tenths in stored.items():
        assert households[role]["household_income_decile"].tolist() == tenths


def test_the_ranking_matches_the_country_models_income_tenths(monkeypatch) -> None:
    """A whole-US report puts households in the installed US model's tenths."""
    from policyengine_us import Simulation

    year = report_execution_input().baseline.year
    sizes = [1, 4, 2, 3, 1, 5, 2, 1, 3, 2, 4, 1]
    weights = [900.0, 1_250.5, 310.0, 75.25, 2_000.0, 640.0] * 2
    # Two households share an income, one has none and one has a negative one.
    incomes = [52_000.0, 31_500.5, -2_400.0, 0.0, 18_250.0, 97_000.0]
    incomes += [31_500.5, 210_000.0, 64_300.0, 12_000.0, 45_750.25, 8_100.0]
    members = {
        f"household_{household}": [
            f"person_{household}_{person}" for person in range(size)
        ]
        for household, size in enumerate(sizes)
    }
    units = {name: {"members": people} for name, people in members.items()}
    model = Simulation(
        situation={
            "people": {
                person: {"age": {year: 40}}
                for people in members.values()
                for person in people
            },
            "families": units,
            "tax_units": units,
            "spm_units": units,
            "households": {
                name: {
                    **units[name],
                    "household_weight": {year: weight},
                    "household_net_income": {year: income},
                }
                for name, weight, income in zip(units, weights, incomes, strict=True)
            },
        }
    )
    columns = ("household_weight", "household_count_people", "household_net_income")
    household = pd.DataFrame(
        {
            "household_id": range(len(sizes)),
            **{column: model.calculate(column, year) for column in columns},
            # No household's own tenth, so every one has to be ranked.
            "household_income_decile": 0,
        }
    )
    assert household["household_net_income"].tolist() == incomes
    assert household["household_count_people"].tolist() == sizes
    model_tenths = model.calculate("household_income_decile", year).tolist()
    assert -1 in model_tenths

    reported = _reported_income_tenths(
        monkeypatch,
        report=_us_report(region="us"),
        households={
            SimulationRole.BASELINE: household,
            SimulationRole.REFORM: household,
        },
    )

    assert reported == {
        SimulationRole.BASELINE: model_tenths,
        SimulationRole.REFORM: model_tenths,
    }


def _uk_report() -> ReportExecutionInput:
    uk_bundle = bundle_provenance().model_copy(
        update={
            "country_package_name": "policyengine-uk",
            "country_package_version": "2.102.3",
        }
    )
    report_payload = report_execution_input().model_dump(mode="json")
    for role, policy in (
        ("baseline", {}),
        (
            "reform",
            {
                "gov.hmrc.income_tax.charges.CB_HITC.phase_out_start": {
                    "2026-01-01.2100-12-31": 70_000
                }
            },
        ),
    ):
        report_payload[role].update(
            {
                "policy": policy,
                "geography": {"country": "uk", "region": "uk"},
                "bundle": uk_bundle.model_dump(mode="json"),
            }
        )
    return ReportExecutionInput.model_validate(report_payload)


def test_a_uk_wide_report_keeps_its_stored_income_tenths(monkeypatch) -> None:
    # A UK simulation isn't split, so the UK model has ranked every household.
    household = _two_part_households(
        [-500.0, 10_000.0, 20_000.0, 30_000.0, 15_000.0, 40_000.0, 50_000.0],
        tenths_within_parts=[-1, 5, 8, 10, 1, 5, 10],
    )

    reported = _reported_income_tenths(
        monkeypatch,
        report=_uk_report(),
        households={
            SimulationRole.BASELINE: household,
            SimulationRole.REFORM: household,
        },
    )

    assert reported == {
        SimulationRole.BASELINE: [-1, 5, 8, 10, 1, 5, 10],
        SimulationRole.REFORM: [-1, 5, 8, 10, 1, 5, 10],
    }


def test_uk_aggregate_without_spm_provenance_is_accepted(monkeypatch) -> None:
    from policyengine_simulation_executor import simulation_output_builder

    report = _uk_report()
    assert report.baseline.options.get("spm") is None
    uk_output = {
        **{
            key: value
            for key, value in CURRENT_SINGLE_YEAR_MACRO_RESULT.items()
            if key != "spm_provenance"
        },
        "congressional_district_impact": None,
    }

    class UKOutputBuilder:
        def __init__(self, **_values):
            pass

        def serialize(self):
            # The real builder dumps SingleYearMacroOutput, which serializes
            # the unset optional SPM receipt as an explicit null.
            return SingleYearMacroOutput.model_validate(uk_output).model_dump(
                mode="json"
            )

    monkeypatch.setattr(
        simulation_output_builder, "SimulationOutputBuilder", UKOutputBuilder
    )
    uk_frames = {
        entity: pd.DataFrame({f"{entity}_id": [1]})
        for entity in ("person", "benunit", "household")
    }
    artifacts = FakeArtifacts()

    aggregate = build_aggregate_report(
        report=report,
        baseline=RetainedSimulationOutput(
            uk_frames, artifacts.add_simulation(report.baseline)
        ),
        reform=RetainedSimulationOutput(
            uk_frames, artifacts.add_simulation(report.reform)
        ),
    )
    assert aggregate["result"]["spm_provenance"] is None
    # A report run checks its aggregate against the payload model it records.
    recorded = AggregateReportArtifactPayload.model_validate(aggregate)
    assert recorded.result["spm_provenance"] is None


@pytest.mark.parametrize(
    ("region", "routed", "omitted"),
    [
        ("uk", True, True),
        ("country/wales", True, True),
        ("uk", False, False),
        ("constituency/E14001063", True, False),
    ],
)
def test_uk_aggregate_omits_area_breakdowns_only_for_routed_national_reports(
    monkeypatch, region: str, *, routed: bool, omitted: bool
) -> None:
    from policyengine_simulation_executor import simulation_output_builder

    monkeypatch.setattr(
        "policyengine_simulation_executor.uk_local_authority_metadata."
        "uk_area_regions_routed",
        lambda: routed,
    )
    observed = {}

    class CapturingBuilder:
        def __init__(self, **values):
            observed.update(values)

        def serialize(self):
            return {}

    monkeypatch.setattr(
        simulation_output_builder, "SimulationOutputBuilder", CapturingBuilder
    )
    payload = _uk_report().model_dump(mode="json")
    for role in ("baseline", "reform"):
        payload[role]["geography"] = {"country": "uk", "region": region}
    report = ReportExecutionInput.model_validate(payload)
    frames = {
        entity: pd.DataFrame({f"{entity}_id": [1]})
        for entity in ("person", "benunit", "household")
    }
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

    assert observed["omit_uk_area_breakdowns"] is omitted
    # The runtime omits them from exactly the same runs.
    from policyengine_simulation_executor import uk_local_authority_metadata

    assert uk_local_authority_metadata.uk_area_breakdowns_omitted("uk", region) is (
        omitted
    )


def test_aggregate_report_wraps_builder_output_with_report_provenance(
    monkeypatch,
) -> None:
    from policyengine_simulation_executor import simulation_output_builder

    _install_release_bundle(monkeypatch)
    report = report_execution_input()
    report = report.model_copy(
        update={"reform": report.reform.model_copy(update={"policy": {}})}
    )
    entities = ("person", "marital_unit", "family", "spm_unit", "tax_unit")

    def frames(income):
        return {
            **{entity: pd.DataFrame({f"{entity}_id": [1]}) for entity in entities},
            "household": pd.DataFrame(
                {"household_id": [1], "household_net_income": [income]}
            ),
        }

    observed = {}

    class CapturingBuilder:
        def __init__(self, **values):
            observed.update(values)

        def serialize(self):
            return {"budget": {"budgetary_impact": 1.0}}

    monkeypatch.setattr(
        simulation_output_builder, "SimulationOutputBuilder", CapturingBuilder
    )
    artifacts = FakeArtifacts()

    result = build_aggregate_report(
        report=report,
        baseline=RetainedSimulationOutput(
            frames(100.0), artifacts.add_simulation(report.baseline)
        ),
        reform=RetainedSimulationOutput(
            frames(120.0), artifacts.add_simulation(report.reform)
        ),
        uk_local_authority_metadata=None,
    )

    assert result == {
        "contract_version": 1,
        "aggregate_schema_version": 1,
        "evaluation_id": str(EVALUATION_ID),
        "requested_aggregates": [item.value for item in report.requested_aggregates],
        "bundle": report.baseline.bundle.model_dump(mode="json"),
        "result": {"budget": {"budgetary_impact": 1.0}},
    }
    assert list(observed) == [
        "country",
        "simulation_params",
        "country_module",
        "dataset",
        "baseline",
        "reform",
        "resolved_data_version",
        "resolved_region_code",
        "uk_local_authority_metadata",
        "omit_uk_area_breakdowns",
    ]
    assert observed["country"] == "us"
    assert observed["simulation_params"] == {
        "country": "us",
        "scope": "macro",
        "data": report.baseline.bundle.dataset.uri,
        "data_version": report.baseline.bundle.dataset.artifact_revision,
        "time_period": str(report.baseline.year),
        "region": report.baseline.geography.region,
    }
    assert observed["dataset"] is observed["baseline"].output_dataset
    for role, income in (("baseline", 100.0), ("reform", 120.0)):
        household = observed[role].output_dataset.data.household
        assert household["household_net_income"].tolist() == [income]
    # The output reports what the main path reports for the default dataset:
    # the release's data version, not the dataset's revision.
    assert observed["resolved_data_version"] == RELEASE_DATA_VERSION
    assert observed["resolved_region_code"] == report.baseline.geography.region
    assert observed["uk_local_authority_metadata"] is None
    assert observed["omit_uk_area_breakdowns"] is False


@pytest.mark.parametrize(
    ("region", "identity", "artifact_revision", "expected"),
    [
        ("us", "populace_us_2024", "0ff35303", RELEASE_DATA_VERSION),
        ("state/CA", "populace_us_2024_acs_local", "28f355b8", "28f355b8"),
        (
            "congressional_district/CA-01",
            "populace_us_2024_acs_local",
            "28f355b8",
            "28f355b8",
        ),
    ],
    ids=["national", "state", "congressional-district"],
)
def test_a_us_run_reports_the_release_version_only_on_the_default_dataset(
    region, identity, artifact_revision, expected, monkeypatch
) -> None:
    from policyengine_simulation_executor.stage12_runtime.aggregation import (
        reported_data_version,
    )

    _install_release_bundle(monkeypatch)
    dataset = bundle_provenance().dataset.model_copy(
        update={"identity": identity, "artifact_revision": artifact_revision}
    )

    assert reported_data_version("us", dataset, region=region) == expected


@pytest.mark.parametrize(
    ("region", "expected"),
    [
        ("constituency/E14001063", UK_RELEASE_DATA_VERSION),
        ("constituency/Clapham and Brixton Hill", UK_RELEASE_DATA_VERSION),
        ("local_authority/E09000022", UK_RELEASE_DATA_VERSION),
        (" Local_Authority/E09000022 ", UK_RELEASE_DATA_VERSION),
        ("uk", UK_LOCAL_AREA_REVISION),
        ("country/wales", UK_LOCAL_AREA_REVISION),
    ],
    ids=[
        "constituency-code",
        "constituency-name",
        "local-authority",
        "local-authority-mixed-case-and-spaces",
        "uk-wide",
        "nation",
    ],
)
def test_a_uk_local_area_dataset_report_gets_the_release_version_only_for_one_area(
    region, expected, monkeypatch
) -> None:
    # API v1's calculation labels a constituency or local-authority run with
    # the release's data version, although it loads the local-area dataset,
    # and its local-area breakdown run with that dataset's revision.
    from policyengine_simulation_executor.stage12_runtime.aggregation import (
        reported_data_version,
    )

    install_uk_release_bundle(monkeypatch)
    dataset = bundle_provenance().dataset.model_copy(
        update={
            "identity": "microcosm_uk_2024_25_dense",
            "artifact_revision": UK_LOCAL_AREA_REVISION,
        }
    )

    assert reported_data_version("uk", dataset, region=region) == expected


def _installed_country(country_code: str):
    """Return the installed bundle's entry for ``country_code``."""
    from policyengine_simulation_executor.stage12_bundle import load_stage12_bundle

    return next(
        item
        for item in load_stage12_bundle().bundle.countries
        if item.country == country_code
    )


def _dataset_provenance(country, identity: str):
    """Return ``country``'s dataset ``identity`` as a simulation names it."""
    from policyengine_simulation_contract.stage12_execution import DatasetProvenance

    dataset = next(item for item in country.datasets if item.identity == identity)
    return DatasetProvenance(
        identity=identity,
        uri=dataset.uri,
        artifact_revision=dataset.artifact_revision,
        data_package_name=country.data_package_name,
        data_package_version=country.data_package_version,
    )


@pytest.mark.parametrize(
    ("country_code", "region"),
    [
        ("us", "us"),
        ("us", "state/CA"),
        ("us", "congressional_district/CA-01"),
        ("uk", "constituency/E14001063"),
        ("uk", "local_authority/E09000022"),
    ],
)
def test_stage12_reports_the_data_version_api_v1s_calculation_reports(
    country_code, region
) -> None:
    # Both read the installed bundle, with nothing stubbed. Since
    # policyengine.py 6.20.0 the US default dataset's revision is a Hugging
    # Face commit, no longer the release's data version.
    from policyengine_simulation_executor.simulation_output_provenance import (
        output_data_version,
    )
    from policyengine_simulation_executor.simulation_runtime import (
        DatasetSelection,
        _selected_dataset_revision,
    )
    from policyengine_simulation_executor.stage12_runtime.aggregation import (
        reported_data_version,
    )

    country = _installed_country(country_code)
    dataset = _dataset_provenance(country, country.dataset_for_region(region))
    selection = DatasetSelection(
        dataset.identity,
        dataset.uri,
        is_default=dataset.identity == country.default_dataset,
    )
    api_v1_label = output_data_version(
        country_code,
        runtime=None,
        resolved=_selected_dataset_revision(country_code, selection),
    )

    assert reported_data_version(country_code, dataset, region=region) == (api_v1_label)


@pytest.mark.parametrize("region", ["uk", "country/wales"])
def test_stage12_labels_a_uk_local_area_report_as_api_v1s_breakdown_run_does(
    region,
) -> None:
    # A UK-wide or nation report on the local-area dataset stands for API
    # v1's local-area breakdown run, which names the local-area dataset's
    # revision. With the installed bundle, nothing stubbed.
    from policyengine_simulation_executor.simulation_runtime import (
        _manifest_dataset_revision,
    )
    from policyengine_simulation_executor.stage12_runtime.aggregation import (
        reported_data_version,
    )

    local_area_dataset = "microcosm_uk_2024_25_dense"
    dataset = _dataset_provenance(_installed_country("uk"), local_area_dataset)
    breakdown_label = _manifest_dataset_revision("uk", local_area_dataset)

    assert breakdown_label == dataset.artifact_revision
    assert reported_data_version("uk", dataset, region=region) == breakdown_label


def test_a_worker_given_combined_baseline_and_reform_input_fails_its_run() -> None:
    report_runs = FakeReportRuns()
    payload = report_run_planned_simulation(SimulationRole.BASELINE).model_dump(
        mode="json"
    )
    payload["baseline"] = {}
    payload["reform"] = {}
    calculated = []

    def recording_calculator(simulation):
        calculated.append(simulation)
        return simulation_frames()

    with pytest.raises(RuntimeError, match="execution failed"):
        run_single_simulation(
            payload,
            simulation_run_context().model_dump(mode="json"),
            required_country="us",
            modal_call_id="fc-baseline-worker",
            dependencies=SimulationWorkerDependencies(
                report_runs=report_runs,
                artifacts=FakeArtifacts(),
                calculator=recording_calculator,
            ),
        )

    assert calculated == []
    run = report_runs.simulation_runs[BASELINE_RUN_ID]
    assert run.status is RunStatus.FAILED
    assert "cannot contain baseline or reform" in run.error_message
