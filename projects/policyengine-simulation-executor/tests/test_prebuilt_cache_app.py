"""Declaration tests for the independent API v2 precompute app."""

from __future__ import annotations

import importlib
import sys
from pathlib import Path
from types import SimpleNamespace

from fixtures.fake_modal import install_fake_modal


def _load(monkeypatch):
    install_fake_modal(monkeypatch)
    sys.modules.pop("src.modal.prebuilt_cache_app", None)
    return importlib.import_module("src.modal.prebuilt_cache_app")


def test_precompute_app_declares_independent_worker_resources(monkeypatch) -> None:
    module = _load(monkeypatch)
    functions = dict(module.app.function_calls)

    assert set(functions) == {
        "plan_artifacts",
        "split_state_sources",
        "build_dataset",
        "build_state_datasets",
        "compute_baseline",
        "verify_determinism",
        "publish_manifest",
    }
    assert functions["build_dataset"]["cpu"] == 8.0
    assert functions["build_dataset"]["memory"] == 65536
    assert functions["build_dataset"]["timeout"] == 7200
    assert functions["split_state_sources"]["cpu"] == 8.0
    assert functions["split_state_sources"]["memory"] == 65536
    assert functions["split_state_sources"]["timeout"] == 7200
    assert functions["build_state_datasets"]["cpu"] == 8.0
    # It prepares one state from that state's own source file, as a worker does.
    assert functions["build_state_datasets"]["memory"] == 32768
    assert functions["build_state_datasets"]["timeout"] == 7200
    assert functions["compute_baseline"]["cpu"] == 8.0
    assert functions["compute_baseline"]["memory"] == 32768
    assert functions["compute_baseline"]["timeout"] == 3600
    # One cached load and one fresh calculation per baseline level.
    assert functions["verify_determinism"]["memory"] == 32768
    assert functions["verify_determinism"]["timeout"] == 7200
    assert module.app.name == "policyengine-v2-prebuilt-cache"


def test_the_state_source_split_wrapper_passes_the_bucket(monkeypatch) -> None:
    module = _load(monkeypatch)
    from policyengine_simulation_executor.prebuilt_cache import state_sources

    buckets = []

    def split_state_sources(bucket):
        buckets.append(bucket)
        return ["UT"]

    monkeypatch.setattr(state_sources, "split_state_sources", split_state_sources)

    assert module.split_state_sources("cache-bucket") == ["UT"]
    assert buckets == ["cache-bucket"]


def test_the_entrypoint_passes_every_worker_function(monkeypatch) -> None:
    module = _load(monkeypatch)
    received = []

    def run_precompute(bucket, *, functions, country):
        received.append((bucket, country, vars(functions)))

    monkeypatch.setattr(module, "run_precompute", run_precompute)
    monkeypatch.setenv("V2_PREBUILT_CACHE_BUCKET", "cache-bucket")

    module.main()

    ((bucket, country, handles),) = received
    assert (bucket, country) == ("cache-bucket", "us")
    assert handles == {
        name: getattr(module, name) for name, _options in module.app.function_calls
    }


def test_the_determinism_check_passes_every_probe_to_the_comparison(
    monkeypatch,
) -> None:
    module = _load(monkeypatch)
    from test_prebuilt_cache_precompute import _plan, _state_baseline_entry

    plan = _plan(exists=True, verified=False)
    state_probe = _state_baseline_entry(2026, "UT", exists=True)
    plan = plan.model_copy(update={"baselines": (*plan.baselines, state_probe)})
    received = []

    def verify(bucket, checked_plan, *probes):
        received.append((bucket, checked_plan, probes))
        return SimpleNamespace(model_dump=lambda: {"equal": True, "differences": []})

    monkeypatch.setattr(module, "verify_determinism_impl", verify)

    verdict = module.verify_determinism(
        "bucket-x",
        plan.model_dump(),
        [plan.baselines[0].model_dump(), state_probe.model_dump()],
    )

    assert verdict == {"equal": True, "differences": []}
    assert received == [("bucket-x", plan, (plan.baselines[0], state_probe))]


def test_the_precompute_image_installs_the_us_and_uk_bundle_data(monkeypatch) -> None:
    module = _load(monkeypatch)
    install = next(
        call for call in module.precompute_image.calls if call[0] == "run_commands"
    )
    command = install[1][0]

    # The UK cache's year files are built from the UK datasets, which are
    # private, so the install step mounts the Hugging Face secret.
    assert "--country us" in command
    assert "--country uk" in command
    assert install[2]["secrets"] == [module.hf_secret]
    # Packages come from the locked environment; the uv environment has no pip.
    assert "--no-packages" in command
    assert "--venv" not in command
    local_source = next(
        call
        for call in module.precompute_image.calls
        if call[0] == "add_local_python_source"
    )
    assert "policyengine_simulation_executor" in local_source[1]
    assert "policyengine_simulation_persistence" in local_source[1]
    assert "policyengine_simulation_output_files" in local_source[1]


def test_precompute_image_refreshes_ca_certificates_before_installing_packages(
    monkeypatch,
) -> None:
    module = _load(monkeypatch)
    calls = module.precompute_image.calls

    assert calls[0][0] == "debian_slim"
    assert calls[1] == ("apt_install", ("ca-certificates",))
    assert calls[2] == (
        "env",
        {"GRPC_DEFAULT_SSL_ROOTS_FILE_PATH": "/etc/ssl/certs/ca-certificates.crt"},
    )
    assert calls[3][0] == "uv_sync"


def test_precompute_app_mounts_only_the_read_only_hugging_face_secret(
    monkeypatch,
) -> None:
    module = _load(monkeypatch)
    read_only_secret = {
        "args": ("pe-uk-private-hf-read-token",),
        "kwargs": {"required_keys": ["HUGGING_FACE_TOKEN"]},
    }
    gcp_secret = {"args": ("policyengine-v2-worker-gcp-credentials",), "kwargs": {}}

    assert module.hf_secret == read_only_secret
    bundle_install = next(
        call for call in module.precompute_image.calls if call[0] == "run_commands"
    )
    assert bundle_install[2]["secrets"] == [read_only_secret]
    for function_name, declaration in module.app.function_calls:
        assert declaration["secrets"] == [gcp_secret, read_only_secret], function_name


def test_state_dataset_wrapper_validates_entries_in_and_dumps_results_out(
    monkeypatch,
) -> None:
    import pytest
    from policyengine_simulation_executor.prebuilt_cache.models import (
        StateDatasetBuildResult,
        StateDatasetPlanEntry,
    )
    from pydantic import ValidationError

    module = _load(monkeypatch)
    entry = StateDatasetPlanEntry(
        country="us",
        year=2026,
        state_code="UT",
        region="state/ut",
        dataset="populace_us_2024_acs_local",
        digest="s1",
        path="state-datasets/us/s1/populace_us_2024_acs_local_year_2026.h5",
        filename="populace_us_2024_acs_local_year_2026.h5",
        folder="prebuilt/us/populace_us_2024_acs_local/UT",
        exists=False,
    )
    result = StateDatasetBuildResult(
        path=entry.path,
        content_sha256="c" * 64,
        size_bytes=5,
        year=2026,
        state_code="UT",
        uploaded=True,
        build_seconds=1.0,
    )
    seen = {}

    def fake_build(bucket, year, expected):
        seen["call"] = (bucket, year, expected)
        return (result,)

    monkeypatch.setattr(module, "build_state_datasets_impl", fake_build)

    assert module.build_state_datasets("cache-bucket", 2026, [entry.model_dump()]) == [
        result.model_dump()
    ]
    assert seen["call"] == ("cache-bucket", 2026, (entry,))
    with pytest.raises(ValidationError):
        module.build_state_datasets("cache-bucket", 2026, [{"year": 2026}])


def test_the_precompute_image_holds_the_static_runtime_files(monkeypatch) -> None:
    # A baseline on the UK's dense dataset reads the local-authority names,
    # as the UK worker does, so the image copies the executor's static files
    # to the path the package reads them from, as every v2 image does.
    module = _load(monkeypatch)
    from src.modal.static_runtime_files import STATIC_RUNTIME_FILES_CONTAINER_DIR

    added_directories = [
        call for call in module.precompute_image.calls if call[0] == "add_local_dir"
    ]
    assert len(added_directories) == 1
    _name, local_directory, container_directory, options = added_directories[0]

    assert container_directory == STATIC_RUNTIME_FILES_CONTAINER_DIR
    assert options == {"copy": True}
    assert (Path(local_directory) / "uk_local_authorities" / "names.csv").is_file()
