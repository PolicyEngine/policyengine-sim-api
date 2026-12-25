"""Tests for the dataset a runtime run loads, and the data version it reports."""

from types import SimpleNamespace

import pytest
from fixtures.macro_output import CURRENT_SINGLE_YEAR_MACRO_RESULT
from fixtures.spm_doubles import installed_spm_selection, spm_capable_simulation
from policyengine_simulation_executor.release_bundle import get_country_release_bundle
from policyengine_simulation_executor.simulation_runtime import (
    DatasetSelection,
    RegionResolution,
    _run_simulation_impl_core,
    resolve_data_folder,
)
from test_simulation_output_fakes import TrackingRuntime


class _StoppedAfterLoadingError(Exception):
    """Raised by a stubbed simulation build once the dataset has loaded."""


def _load_through_runtime(
    monkeypatch, *, region_resolution, selection, run_folder, time_period=2026
):
    """Run the annual runtime up to its dataset load and return what it did.

    ``run_folder`` is what finding the run's folder returns. When it is an
    error, finding the folder raises it, and the run must fail with it.
    """
    from policyengine_simulation_executor.prebuilt_cache import levels

    load_calls = []
    lookups = []

    def fake_load_dataset(_params, *, country_module, selection, data_folder=None):
        load_calls.append({"selection": selection, "data_folder": data_folder})
        return object()

    def fake_run_dataset_folder(run, data_folder):
        lookups.append({"run": run, "data_folder": data_folder})
        if isinstance(run_folder, Exception):
            raise run_folder
        return run_folder

    def stop_after_loading(*_args, **_kwargs):
        raise _StoppedAfterLoadingError

    monkeypatch.setattr(
        "policyengine_simulation_executor.simulation_runtime._country_module",
        lambda _country: SimpleNamespace(model=SimpleNamespace(version="2.2.1")),
    )
    monkeypatch.setattr(
        "policyengine_simulation_executor.simulation_runtime.resolve_region",
        lambda **_kwargs: region_resolution,
    )
    monkeypatch.setattr(
        "policyengine_simulation_executor.simulation_runtime._resolve_dataset_selection",
        lambda _params, *, region_resolution: selection,
    )
    monkeypatch.setattr(
        "policyengine_simulation_executor.simulation_runtime._load_dataset",
        fake_load_dataset,
    )
    monkeypatch.setattr(levels, "run_dataset_folder", fake_run_dataset_folder)
    monkeypatch.setattr(
        "policyengine_simulation_executor.simulation_runtime._build_simulation",
        stop_after_loading,
    )
    runtime = TrackingRuntime()
    expected_error = (
        type(run_folder)
        if isinstance(run_folder, Exception)
        else _StoppedAfterLoadingError
    )
    with pytest.raises(expected_error):
        _run_simulation_impl_core(
            {
                "country": "us",
                "region": region_resolution.code,
                "time_period": time_period,
                "baseline": {},
                "reform": {},
            },
            runtime=runtime,
        )
    return SimpleNamespace(
        load_calls=load_calls, lookups=lookups, context=dict(runtime.context)
    )


def _regional_selection():
    return DatasetSelection(
        name="populace_us_2024_acs_local",
        uri="hf://policyengine/populace-us/populace_us_2024_acs_local.h5@rev",
        is_default=False,
    )


def _folder(folder, dataset_source=None):
    from policyengine_simulation_executor.prebuilt_cache.levels import PrebuiltFolder

    return PrebuiltFolder(folder=folder, dataset_source=dataset_source)


def test_runtime_loads_a_state_from_its_baked_folder(monkeypatch):
    utah = RegionResolution(code="state/ut", dataset_reference="ref", state_code="UT")
    loaded = _load_through_runtime(
        monkeypatch,
        region_resolution=utah,
        selection=_regional_selection(),
        run_folder=_folder("/opt/policyengine/data/prebuilt/us/acs/UT", "baked_state"),
    )

    assert loaded.load_calls == [
        {
            "selection": _regional_selection(),
            "data_folder": "/opt/policyengine/data/prebuilt/us/acs/UT",
        }
    ]
    assert len(loaded.lookups) == 1
    run = loaded.lookups[0]["run"]
    assert (run.country, run.year, run.region, run.dataset) == (
        "us",
        2026,
        utah,
        _regional_selection(),
    )
    assert loaded.lookups[0]["data_folder"] == resolve_data_folder()
    assert loaded.context["dataset_source"] == "baked_state"


def test_runtime_reports_a_state_prepared_during_the_run_as_on_demand(monkeypatch):
    prepared = "/tmp/acs/prebuilt/us/acs/UT"
    loaded = _load_through_runtime(
        monkeypatch,
        region_resolution=RegionResolution(
            code="congressional_district/UT-01",
            dataset_reference="ref",
            state_code="UT",
        ),
        selection=_regional_selection(),
        run_folder=_folder(prepared, "on_demand"),
        time_period=2030,
    )

    assert loaded.load_calls[0]["data_folder"] == prepared
    assert loaded.lookups[0]["run"].year == 2030
    assert loaded.context["dataset_source"] == "on_demand"


def test_runtime_reports_a_state_it_could_not_prepare_as_on_demand(monkeypatch):
    loaded = _load_through_runtime(
        monkeypatch,
        region_resolution=RegionResolution(
            code="state/ut", dataset_reference="ref", state_code="UT"
        ),
        selection=_regional_selection(),
        run_folder=RuntimeError("There is no source file of UT"),
    )

    assert loaded.load_calls == []
    assert loaded.context["dataset_source"] == "on_demand"


def _default_selection():
    bundle = get_country_release_bundle("us")
    return DatasetSelection(
        name=bundle.default_dataset,
        uri=bundle.default_dataset_uri,
        is_default=True,
    )


def test_runtime_loads_a_national_run_from_its_prebuilt_folder(monkeypatch):
    loaded = _load_through_runtime(
        monkeypatch,
        region_resolution=RegionResolution(code="us"),
        selection=_default_selection(),
        run_folder=_folder("/opt/policyengine/data/prebuilt/us/populace/all"),
    )

    assert loaded.load_calls[0]["data_folder"] == (
        "/opt/policyengine/data/prebuilt/us/populace/all"
    )
    assert "dataset_source" not in loaded.context


def test_runtime_loads_a_national_run_from_the_default_folder(monkeypatch):
    loaded = _load_through_runtime(
        monkeypatch,
        region_resolution=RegionResolution(code="us"),
        selection=_default_selection(),
        run_folder=None,
    )

    assert loaded.load_calls[0]["data_folder"] is None
    assert "dataset_source" not in loaded.context


def _builder_data_version(monkeypatch, *, region_resolution, dataset_selection):
    """Run the annual runtime and return the data version it gives the builder."""
    from policyengine_simulation_executor.prebuilt_cache import levels

    selection = installed_spm_selection()
    simulations = [spm_capable_simulation(selection), spm_capable_simulation(selection)]
    builder_calls = []

    class FakeSimulationOutputBuilder:
        def __init__(self, **kwargs):
            builder_calls.append(kwargs)

        def serialize(self):
            return dict(CURRENT_SINGLE_YEAR_MACRO_RESULT)

    monkeypatch.setattr(
        "policyengine_simulation_executor.simulation_runtime._country_module",
        lambda _country: SimpleNamespace(model=SimpleNamespace(version="2.2.1")),
    )
    monkeypatch.setattr(
        "policyengine_simulation_executor.simulation_runtime.resolve_region",
        lambda **_kwargs: region_resolution,
    )
    monkeypatch.setattr(
        "policyengine_simulation_executor.simulation_runtime._resolve_dataset_selection",
        lambda _params, *, region_resolution: dataset_selection,
    )
    monkeypatch.setattr(levels, "run_dataset_folder", lambda _run, _data_folder: None)
    monkeypatch.setattr(
        "policyengine_simulation_executor.simulation_runtime._load_dataset",
        lambda _params, country_module, selection, data_folder=None: object(),
    )
    build_iter = iter(simulations)
    monkeypatch.setattr(
        "policyengine_simulation_executor.simulation_runtime._build_simulation",
        lambda *_args, **_kwargs: next(build_iter),
    )
    monkeypatch.setattr(
        "policyengine_simulation_executor.simulation_runtime.SimulationOutputBuilder",
        FakeSimulationOutputBuilder,
    )

    _run_simulation_impl_core(
        {
            "country": "us",
            "region": region_resolution.code,
            "baseline": {},
            "reform": {},
        },
        runtime=TrackingRuntime(),
    )
    return builder_calls[0]["resolved_data_version"]


def test_a_state_run_reports_the_revision_of_the_dataset_it_loads(monkeypatch):
    from policyengine.provenance.manifest import get_release_manifest

    bundle = get_country_release_bundle("us")
    regional = "populace_us_2024_acs_local"

    data_version = _builder_data_version(
        monkeypatch,
        region_resolution=RegionResolution(
            code="state/ut", dataset_reference="ref", state_code="UT"
        ),
        dataset_selection=DatasetSelection(
            name=regional, uri=bundle.dataset_uris[regional], is_default=False
        ),
    )

    assert data_version == get_release_manifest("us").datasets[regional].revision
    assert data_version != bundle.data_version


def test_a_national_run_keeps_the_release_data_version(monkeypatch):
    bundle = get_country_release_bundle("us")

    data_version = _builder_data_version(
        monkeypatch,
        region_resolution=RegionResolution(code="us"),
        dataset_selection=DatasetSelection(
            name=bundle.default_dataset,
            uri=bundle.default_dataset_uri,
            is_default=True,
        ),
    )

    assert data_version is None
