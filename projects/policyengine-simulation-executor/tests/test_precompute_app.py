"""Modal-facing shape of the precompute app.

Only the declarations live in the app module (bodies are in
policyengine_simulation_executor.precompute and are tested in
test_precompute.py), so these tests assert the declarations — function
resources, secrets, the image's local-source mount — plus the wrapper
bodies' serialization boundary (validate dicts in, dump models out) and
the local entrypoint's wiring.
"""

import importlib
import sys

import pytest
from fixtures.fake_modal import install_fake_modal
from pydantic import ValidationError

_WORKER_FUNCTIONS = (
    "plan_artifacts",
    "split_state_sources",
    "build_dataset",
    "build_state_datasets",
    "compute_baseline",
    "verify_determinism",
    "publish_manifest",
)


@pytest.fixture
def precompute_module(monkeypatch):
    install_fake_modal(monkeypatch)
    for env in (
        "POLICYENGINE_VERSION",
        "POLICYENGINE_CORE_VERSION",
        "POLICYENGINE_US_VERSION",
        "POLICYENGINE_UK_VERSION",
    ):
        monkeypatch.setenv(env, "0.0.0-test")
    # Image construction requires a reviewed bundle's calculator selection.
    monkeypatch.setenv("POLICYENGINE_VERSION", "5.2.0")
    # A developer following the local-deploy instructions may have the
    # digests exported; importing src.modal.app must not reach for GCS.
    monkeypatch.delenv("POLICYENGINE_MANIFEST_DIGEST", raising=False)
    monkeypatch.delenv("POLICYENGINE_UK_MANIFEST_DIGEST", raising=False)
    for module in ("src.modal.app", "src.modal.precompute_app"):
        sys.modules.pop(module, None)
    module = importlib.import_module("src.modal.precompute_app")
    yield module
    for name in ("src.modal.app", "src.modal.precompute_app"):
        sys.modules.pop(name, None)


def _function_kwargs(module, name):
    return dict(module.app.function_calls)[name]


def test_declares_exactly_the_worker_functions(precompute_module):
    assert [name for name, _ in precompute_module.app.function_calls] == list(
        _WORKER_FUNCTIONS
    )


@pytest.mark.parametrize("name", _WORKER_FUNCTIONS)
def test_every_worker_function_carries_gcp_secret(precompute_module, name):
    secrets = _function_kwargs(precompute_module, name)["secrets"]
    assert {
        "args": ("gcp-credentials",),
        "kwargs": {"environment_name": "main"},
    } in secrets
    assert {
        "args": ("pe-uk-private-hf-read-token",),
        "kwargs": {"required_keys": ["HUGGING_FACE_TOKEN"]},
    } in secrets
    assert all(
        secret.get("args") != ("policyengine-data-credentials",) for secret in secrets
    )


def test_compute_baseline_requests_8_cpus_and_32_gib(precompute_module):
    kwargs = _function_kwargs(precompute_module, "compute_baseline")
    assert kwargs["cpu"] == 8.0
    assert kwargs["memory"] == 32768
    assert kwargs["timeout"] == 3600


def test_dataset_builder_gets_dataset_build_scale_resources(precompute_module):
    kwargs = _function_kwargs(precompute_module, "build_dataset")
    assert kwargs["cpu"] == 8.0
    assert kwargs["memory"] == 65536


def test_the_state_source_split_has_room_for_the_whole_dataset(precompute_module):
    kwargs = _function_kwargs(precompute_module, "split_state_sources")
    assert kwargs["cpu"] == 8.0
    assert kwargs["memory"] == 65536
    assert kwargs["timeout"] == 2 * 60 * 60


def test_state_dataset_builder_gets_a_workers_memory(precompute_module):
    kwargs = _function_kwargs(precompute_module, "build_state_datasets")
    assert kwargs["cpu"] == 8.0
    # It prepares one state from that state's own source file, as a worker does.
    assert kwargs["memory"] == 32768
    assert kwargs["timeout"] == 2 * 60 * 60


def test_the_state_source_split_wrapper_passes_the_bucket(
    precompute_module, monkeypatch
):
    from policyengine_simulation_executor.prebuilt_cache import state_sources

    buckets = []

    def split_state_sources(bucket):
        buckets.append(bucket)
        return ["UT"]

    monkeypatch.setattr(state_sources, "split_state_sources", split_state_sources)

    assert precompute_module.split_state_sources("bucket-x") == ["UT"]
    assert buckets == ["bucket-x"]


def test_state_dataset_wrapper_validates_entries_in_and_dumps_results_out(
    precompute_module, monkeypatch
):
    from policyengine_simulation_executor import precompute as lib
    from policyengine_simulation_executor.precompute_models import (
        YearFileBuildResult,
        YearFilePlanEntry,
    )

    entry = YearFilePlanEntry(
        country="us",
        level="state",
        year=2026,
        dataset="populace_local",
        region="state/ut",
        subset_code="UT",
        digest="yf1",
        path="year-files/us/yf1/populace_local_year_2026.h5",
        filename="populace_local_year_2026.h5",
        folder="prebuilt/us/populace_local/UT",
        exists=False,
    )
    result = YearFileBuildResult(
        year=2026, path=entry.path, uploaded=True, size_bytes=5, build_seconds=1.0
    )
    seen = {}

    def fake_build_year_files(bucket, year, expected):
        seen["call"] = (bucket, year, expected)
        return [result]

    monkeypatch.setattr(lib, "build_year_files_impl", fake_build_year_files)

    assert precompute_module.build_state_datasets(
        "bucket-x", 2026, [entry.model_dump()]
    ) == [result.model_dump()]
    assert seen["call"] == ("bucket-x", 2026, [entry])
    with pytest.raises(ValidationError):
        precompute_module.build_state_datasets("bucket-x", 2026, [{"year": 2026}])


def test_image_includes_local_source(precompute_module):
    calls = precompute_module.precompute_image.calls
    local_source = [call for call in calls if call[0] == "add_local_python_source"]
    assert local_source, "precompute image must mount executor source"
    assert set(local_source[-1][1]) == {
        "src.modal",
        "policyengine_simulation_executor",
        "policyengine_simulation_observability",
        "policyengine_simulation_contract",
    }


def _sample_plan():
    from policyengine_simulation_executor.precompute_models import PrecomputePlan

    return PrecomputePlan.model_validate(
        {
            "country": "us",
            "year_files": [
                {
                    "country": "us",
                    "level": "national",
                    "year": 2026,
                    "dataset": "populace",
                    "region": None,
                    "subset_code": None,
                    "digest": "d1",
                    "path": "year-files/us/d1/populace_year_2026.h5",
                    "filename": "populace_year_2026.h5",
                    "folder": "prebuilt/us/populace/all",
                    "exists": False,
                }
            ],
            "baselines": [
                {
                    "country": "us",
                    "level": "state_group",
                    "year": 2026,
                    "region": "region_group/state/ca",
                    "label": "group 16 of 20",
                    "request": {
                        "country": "us",
                        "scope": "macro",
                        "region_group": ["state/ca"],
                        "time_period": 2026,
                    },
                    "year_file_path": "year-files/us/d1/populace_year_2026.h5",
                    "year_file_filename": "populace_year_2026.h5",
                    "folder": "prebuilt/us/populace/all",
                    "digest": "b1",
                    "path": "baselines/us/b1/bl3-aaaa.h5",
                    "simulation_id": "bl3-aaaa",
                    "storage_id": "bl3-aaaa",
                    "exists": False,
                }
            ],
            "receipt": {
                "policyengine_version": "4.22.0",
                "policyengine_core_version": "3.33.3",
                "model_version": "1.0.0",
                "data_version": "1.2.3",
                "data_artifact_revision": "rev-abc",
                "default_dataset": "populace",
            },
        }
    )


def test_wrappers_validate_dicts_in_and_dump_models_out(precompute_module, monkeypatch):
    """The wrappers ARE the Modal serialization boundary.

    Dict in, validated model to the impl, model back, dict out.
    """
    from policyengine_simulation_executor import precompute as lib
    from policyengine_simulation_executor.precompute_models import (
        BaselineComputeResult,
        DeterminismVerdict,
        YearFileBuildResult,
    )

    plan = _sample_plan()
    seen = {}

    def fake_plan_artifacts(bucket, country):
        seen["plan"] = (bucket, country)
        return plan

    monkeypatch.setattr(lib, "plan_artifacts_impl", fake_plan_artifacts)
    assert precompute_module.plan_artifacts("bucket-x", "us") == plan.model_dump()
    assert seen["plan"] == ("bucket-x", "us")

    dataset_result = YearFileBuildResult(
        year=2026, path="p", uploaded=True, build_seconds=1.0, size_bytes=3
    )

    def fake_build_year_files(bucket, year, expected):
        seen["dataset"] = (bucket, year, expected)
        return [dataset_result]

    monkeypatch.setattr(lib, "build_year_files_impl", fake_build_year_files)
    assert (
        precompute_module.build_dataset("bucket-x", plan.year_files[0].model_dump())
        == dataset_result.model_dump()
    )
    assert seen["dataset"] == ("bucket-x", 2026, [plan.year_files[0]])

    baseline_result = BaselineComputeResult(
        year=2026,
        label="group 16 of 20",
        simulation_id="bl3-aaaa",
        outcome="miss",
        uploaded=True,
        compute_seconds=2.0,
        size_bytes=3,
    )

    def fake_compute_baseline(bucket, expected):
        seen["baseline"] = (bucket, expected)
        return baseline_result

    monkeypatch.setattr(lib, "compute_baseline_impl", fake_compute_baseline)
    assert (
        precompute_module.compute_baseline("bucket-x", plan.baselines[0].model_dump())
        == baseline_result.model_dump()
    )
    assert seen["baseline"] == ("bucket-x", plan.baselines[0])

    verdict = DeterminismVerdict(equal=True, differences=[])
    monkeypatch.setattr(
        lib, "verify_determinism_impl", lambda _bucket, _expected: verdict
    )
    assert (
        precompute_module.verify_determinism("bucket-x", plan.baselines[0].model_dump())
        == verdict.model_dump()
    )

    def fake_publish_manifest(bucket, validated):
        seen["publish"] = (bucket, validated)
        return "digest-abc"

    monkeypatch.setattr(lib, "publish_manifest_impl", fake_publish_manifest)
    # publish_manifest returns the bare digest string — no dump.
    assert (
        precompute_module.publish_manifest("bucket-x", plan.model_dump())
        == "digest-abc"
    )
    assert seen["publish"] == ("bucket-x", plan)


def test_wrappers_reject_malformed_input_at_the_edge(precompute_module):
    with pytest.raises(ValidationError):
        precompute_module.build_dataset("bucket-x", {"year": 2026})
    with pytest.raises(ValidationError):
        precompute_module.compute_baseline("bucket-x", {"unexpected": True})


def test_local_entrypoint_wires_bucket_force_and_handles(
    precompute_module, monkeypatch
):
    from policyengine_simulation_executor import artifact_store
    from policyengine_simulation_executor import precompute as lib

    captured = {}

    def fake_run_precompute(bucket, *, country, force, functions):
        captured["bucket"] = bucket
        captured["country"] = country
        captured["force"] = force
        captured["handles"] = vars(functions)
        return "digest"

    monkeypatch.setattr(
        artifact_store, "resolve_bucket_name", lambda _explicit=None: "bucket-env"
    )
    monkeypatch.setattr(lib, "run_precompute", fake_run_precompute)

    precompute_module.main(force=True)
    assert captured["bucket"] == "bucket-env"
    assert captured["country"] == "us"
    assert captured["force"] is True
    precompute_module.main(country="uk")
    assert captured["country"] == "uk"
    assert captured["force"] is False
    assert captured["handles"] == {
        "plan_artifacts": precompute_module.plan_artifacts,
        "split_state_sources": precompute_module.split_state_sources,
        "build_dataset": precompute_module.build_dataset,
        "build_state_datasets": precompute_module.build_state_datasets,
        "compute_baseline": precompute_module.compute_baseline,
        "verify_determinism": precompute_module.verify_determinism,
        "publish_manifest": precompute_module.publish_manifest,
    }
