"""Tests that a v2 coordinator call's record names the report it runs.

API v1's ``run_simulation`` records name each run's country, region,
breakdown, scope, simulation year, report type and .py version, which the
run-time tracker's weekly copy reads. A v2 coordinator call names the same,
under the same attribute names, from its own request: the report's year,
geography and dataset, and the request's ``report_type``, which the
simulation service sets on each year of a budget window. Its runtime carries
the app's .py version as its service version, and its operation names the
Modal app, as the v2 simulation workers' do.
"""

from __future__ import annotations

import importlib
import importlib.metadata
import sys
from contextlib import contextmanager
from uuid import UUID

import pytest
from fixtures.fake_modal import install_fake_modal
from policyengine_simulation_contract.stage12_execution import (
    BundleProvenance,
    CountryId,
    DatasetArtifactMediaType,
    DatasetArtifactReference,
    DatasetPopulationInput,
    DatasetProvenance,
    GeographySelection,
    ReportAggregate,
    ReportExecutionInput,
    SimulationExecutionInput,
    SimulationRole,
)
from policyengine_simulation_executor import stage12_runtime
from policyengine_simulation_executor.stage12_runtime import (
    local_area_datasets,
    operation_records,
)

COORDINATOR_RESULT = {"ok": True}
REPORT_RUN_ID = UUID("00000000-0000-4000-8000-0000000000a1")
LOCAL_AREA_DATASET = "microcosm_uk_2024_25_dense"
# The attributes this change adds to the coordinator's record.
REPORT_ATTRIBUTE_NAMES = (
    "country",
    "region",
    "breakdown",
    "scope",
    "simulation_year",
    "report_type",
)


class _OperationRecordingRuntime:
    """Keeps the attributes each operation opens with."""

    def __init__(self) -> None:
        self.operation_attributes: list[dict] = []

    def set_context(self, **_attributes: object) -> None:
        return None

    def capture_context(self) -> dict:
        return {}

    @contextmanager
    def operation(self, _name, *, attributes, **_keywords):
        self.operation_attributes.append(dict(attributes))
        yield

    def shutdown(self) -> None:
        return None


@pytest.fixture
def v2_app(monkeypatch):
    """Import the v2 app afresh, with the coordinator's work stubbed."""
    install_fake_modal(monkeypatch)
    sys.modules.pop("src.modal.v2_images", None)
    sys.modules.pop("src.modal.v2_app", None)
    app = importlib.import_module("src.modal.v2_app")
    monkeypatch.setattr(app.modal, "current_function_call_id", lambda: "fc-call")
    monkeypatch.setattr(
        stage12_runtime,
        "coordinate_window_year",
        lambda _coordinate, **_keywords: COORDINATOR_RESULT,
    )
    yield app
    sys.modules.pop("src.modal.v2_images", None)
    sys.modules.pop("src.modal.v2_app", None)


def _side(
    role: SimulationRole, *, country: CountryId, region: str, dataset: str
) -> SimulationExecutionInput:
    dataset_uri = f"hf://policyengine/data/{dataset}.h5@revision"
    return SimulationExecutionInput(
        evaluation_id=REPORT_RUN_ID,
        simulation_execution_id=UUID(int=1 if role is SimulationRole.BASELINE else 2),
        role=role,
        policy={},
        population=DatasetPopulationInput(
            artifact=DatasetArtifactReference(
                uri=dataset_uri,
                media_type=DatasetArtifactMediaType.HDF5,
                content_sha256="d" * 64,
            )
        ),
        year=2026,
        geography=GeographySelection(country=country, region=region),
        bundle=BundleProvenance(
            policyengine_version="6.20.0",
            country_package_name=f"policyengine-{country}",
            country_package_version="1.0.0",
            dataset=DatasetProvenance(
                identity=dataset,
                uri=dataset_uri,
                artifact_revision="revision",
                data_package_name=f"policyengine-{country}-data",
                data_package_version="1.0.0",
            ),
            bundle_manifest_sha256="b" * 64,
        ),
    )


def _report_payload(
    *,
    country: CountryId = "us",
    region: str = "state/ca",
    dataset: str = "enhanced_cps_2024",
    report_type: str | None = None,
) -> dict:
    """Return a coordinator request as the simulation service sends it."""
    payload = ReportExecutionInput(
        evaluation_id=REPORT_RUN_ID,
        baseline=_side(
            SimulationRole.BASELINE, country=country, region=region, dataset=dataset
        ),
        reform=_side(
            SimulationRole.REFORM, country=country, region=region, dataset=dataset
        ),
        requested_aggregates=tuple(ReportAggregate),
    ).model_dump(mode="json")
    if report_type is not None:
        payload["report_type"] = report_type
    return payload


def _report_run_context() -> dict:
    return {"report_run": {"report_run_id": str(REPORT_RUN_ID)}}


def _coordinator_call(v2_app, monkeypatch, payload: dict, context: dict | None = None):
    """Call the coordinator; return its result, runtime identity and attributes."""
    runtime = _OperationRecordingRuntime()
    runtime_identities: list[dict] = []

    def configure_recording_runtime(**identity):
        runtime_identities.append(identity)
        return runtime

    monkeypatch.setattr(
        v2_app, "init_process_observability", configure_recording_runtime
    )
    result = v2_app.coordinate_report(
        payload, context or _report_run_context(), observability_context=None
    )
    [identity] = runtime_identities
    [attributes] = runtime.operation_attributes
    return result, identity, attributes


def test_the_coordinator_call_names_its_app_and_py_version(v2_app, monkeypatch):
    _, identity, attributes = _coordinator_call(v2_app, monkeypatch, _report_payload())

    # The .py version installed in the coordinator's image, as the workers'.
    assert identity.get("service_version") == importlib.metadata.version("policyengine")
    # The service name stays the coordinator's, as existing queries expect.
    assert identity["service_name"] == "policyengine-stage12-coordinator"
    assert attributes.get("modal_app_name") == v2_app.APP_NAME


def test_the_coordinator_record_names_the_reports_country_region_year_and_scope(
    v2_app, monkeypatch
):
    result, _, attributes = _coordinator_call(v2_app, monkeypatch, _report_payload())

    assert result == COORDINATOR_RESULT
    assert {name: attributes.get(name) for name in REPORT_ATTRIBUTE_NAMES} == {
        "country": "us",
        "region": "state/ca",
        "breakdown": None,
        "scope": "macro",
        "simulation_year": 2026,
        "report_type": "single_year",
    }
    # A report on a region's own dataset names no breakdown, as API v1's do.
    assert "breakdown" not in attributes
    # The attributes the record named before stay as they were.
    assert attributes["runner_name"] == "stage12"
    assert attributes["execution_mode"] == "authoritative"
    assert attributes["database_row_id"] == str(REPORT_RUN_ID)


def test_every_coordinator_record_names_api_v2s_own_report(v2_app, monkeypatch):
    # Nothing reads the context's field naming API v1's call any more: a call
    # that names it still runs, and records, API v2's own report.
    context = {
        **_report_run_context(),
        "production_function_call_id": "fc-api-v1-call",
    }

    _, _, attributes = _coordinator_call(
        v2_app, monkeypatch, _report_payload(), context
    )

    assert attributes["execution_mode"] == "authoritative"


def test_a_budget_window_years_record_names_its_report_type(v2_app, monkeypatch):
    _, _, attributes = _coordinator_call(
        v2_app, monkeypatch, _report_payload(report_type="budget_window_year")
    )

    assert attributes.get("report_type") == "budget_window_year"


def _route_uk_areas_to_the_local_area_dataset(monkeypatch) -> None:
    monkeypatch.setattr(local_area_datasets, "uk_area_regions_routed", lambda: True)
    monkeypatch.setattr(
        local_area_datasets, "routed_uk_area_dataset_name", lambda: LOCAL_AREA_DATASET
    )


def test_a_uk_local_area_reports_record_names_api_v1s_breakdown(v2_app, monkeypatch):
    """A report on the local-area dataset is API v1's ``local_areas`` breakdown."""
    _route_uk_areas_to_the_local_area_dataset(monkeypatch)

    _, _, attributes = _coordinator_call(
        v2_app,
        monkeypatch,
        _report_payload(country="uk", region="uk", dataset=LOCAL_AREA_DATASET),
    )

    assert (
        attributes.get("country"),
        attributes.get("region"),
        attributes.get("breakdown"),
    ) == ("uk", "uk", "local_areas")


def test_a_uk_wide_report_on_its_own_dataset_names_no_breakdown(v2_app, monkeypatch):
    _route_uk_areas_to_the_local_area_dataset(monkeypatch)

    _, _, attributes = _coordinator_call(
        v2_app,
        monkeypatch,
        _report_payload(country="uk", region="uk", dataset="enhanced_frs_2023_24"),
    )

    assert (attributes.get("country"), attributes.get("region")) == ("uk", "uk")
    assert "breakdown" not in attributes


def test_a_request_that_cannot_be_read_still_runs_naming_none_of_them(
    v2_app, monkeypatch
):
    """Telemetry never fails a call: the coordinator itself refuses the request."""
    result, _, attributes = _coordinator_call(
        v2_app, monkeypatch, {"contract_version": 1}
    )

    assert result == COORDINATOR_RESULT
    assert not set(REPORT_ATTRIBUTE_NAMES) & set(attributes)
    assert attributes["runner_name"] == "stage12"


def test_a_local_area_check_that_fails_still_runs_naming_no_breakdown(
    v2_app, monkeypatch
):
    """The coordinator decides the local-area work again when it aggregates."""

    def failing_local_area_check(_report):
        message = "release manifest unreadable"
        raise RuntimeError(message)

    monkeypatch.setattr(
        operation_records, "is_local_area_report", failing_local_area_check
    )

    result, _, attributes = _coordinator_call(
        v2_app,
        monkeypatch,
        _report_payload(country="uk", region="uk", dataset=LOCAL_AREA_DATASET),
    )

    assert result == COORDINATOR_RESULT
    assert "breakdown" not in attributes
    assert (attributes.get("country"), attributes.get("region")) == ("uk", "uk")


def test_the_report_attributes_reach_the_operation_record(
    v2_app, monkeypatch, recorded_observability_runtime
):
    runtime, written_records = recorded_observability_runtime
    monkeypatch.setattr(v2_app, "init_process_observability", lambda **_: runtime)
    _route_uk_areas_to_the_local_area_dataset(monkeypatch)

    v2_app.coordinate_report(
        _report_payload(
            country="uk",
            region="uk",
            dataset=LOCAL_AREA_DATASET,
            report_type="budget_window_year",
        ),
        _report_run_context(),
        observability_context=None,
    )

    [completion] = [
        record
        for record in written_records
        if record.get("event.name") == "operation.completed"
    ]
    # Read after the package's attribute filter, which drops some key names.
    recorded = completion["attributes"]
    assert {name: recorded.get(name) for name in REPORT_ATTRIBUTE_NAMES} == {
        "country": "uk",
        "region": "uk",
        "breakdown": "local_areas",
        "scope": "macro",
        "simulation_year": 2026,
        "report_type": "budget_window_year",
    }
    assert recorded.get("modal_app_name") == v2_app.APP_NAME
