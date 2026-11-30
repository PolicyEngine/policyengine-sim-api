"""Tests for the aggregate report a Stage 12 coordinator writes."""

from __future__ import annotations

import json
from hashlib import sha256
from types import SimpleNamespace
from uuid import uuid4

import pandas as pd
import pytest
from fixtures.macro_output import CURRENT_SINGLE_YEAR_MACRO_RESULT
from policyengine_simulation_contract.macro_output import SingleYearMacroOutput
from policyengine_simulation_contract.stage12_execution import (
    ReportExecutionInput,
    SimulationRole,
)
from policyengine_simulation_executor.stage12_runtime import (
    RetainedSimulationOutput,
    SimulationWorkerDependencies,
    _build_spm_result,
    build_aggregate_report,
    run_single_simulation,
    simulation_input_sha256,
)
from stage12_fake_stores import FakeArtifacts, FakeStore, simulation_frames
from stage12_runtime_support import (
    EVALUATION_ID,
    bundle_provenance,
    invocation_context,
    planned_simulation,
    report_execution_input,
    simulation_execution_input,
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


def test_uk_aggregate_without_spm_provenance_is_written(monkeypatch) -> None:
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

    aggregate_reference = artifacts.write_aggregate(
        prefix=invocation_context().artifact_prefix, payload=aggregate
    )

    stored_aggregate = artifacts.read(aggregate_reference.uri)
    assert aggregate_reference.content_sha256 == sha256(stored_aggregate).hexdigest()
    assert json.loads(stored_aggregate)["result"]["spm_provenance"] is None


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


UK_RELEASE_DATA_VERSION = "microcosm-uk-2024-25-national-release"
UK_LOCAL_AREA_REVISION = "microcosm-uk-2024-25-dense-revision"


@pytest.mark.parametrize(
    ("region", "expected"),
    [
        ("constituency/E14001063", UK_RELEASE_DATA_VERSION),
        ("local_authority/E09000022", UK_RELEASE_DATA_VERSION),
        ("uk", UK_LOCAL_AREA_REVISION),
        ("country/wales", UK_LOCAL_AREA_REVISION),
    ],
    ids=["constituency", "local-authority", "uk-wide", "nation"],
)
def test_a_uk_report_on_the_local_area_dataset_reports_the_release_version_for_one_area(
    region, expected, monkeypatch
) -> None:
    # API v1's calculation labels a constituency or local-authority run with
    # the release's data version, although it loads the local-area dataset,
    # and its local-area breakdown run with that dataset's revision.
    from policyengine_simulation_executor import release_bundle
    from policyengine_simulation_executor.stage12_runtime.aggregation import (
        reported_data_version,
    )

    installed_uk_release = SimpleNamespace(
        default_dataset="microcosm_uk_2024_25", data_version=UK_RELEASE_DATA_VERSION
    )
    monkeypatch.setattr(
        release_bundle,
        "get_country_release_bundle",
        lambda _country: installed_uk_release,
    )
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


def test_single_worker_rejects_combined_baseline_and_reform_input() -> None:
    payload = planned_simulation(SimulationRole.BASELINE).model_dump(mode="json")
    payload["baseline"] = {}
    payload["reform"] = {}

    with pytest.raises(ValueError, match="cannot contain baseline or reform"):
        run_single_simulation(
            payload,
            invocation_context().model_dump(mode="json"),
            required_country="us",
            dependencies=SimulationWorkerDependencies(
                store=FakeStore(),
                artifacts=FakeArtifacts(),
                calculator=lambda _: simulation_frames(),
            ),
        )


def test_simulation_input_digest_excludes_temporary_record_identifiers() -> None:
    original = simulation_execution_input(SimulationRole.BASELINE)
    recreated = original.model_copy(
        update={
            "evaluation_id": uuid4(),
            "simulation_execution_id": uuid4(),
        }
    )

    assert simulation_input_sha256(original) == simulation_input_sha256(recreated)
