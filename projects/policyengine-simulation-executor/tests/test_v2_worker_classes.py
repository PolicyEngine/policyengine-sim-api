"""The v2 runtime's simulation workers: Modal classes restored from memory snapshots."""

from __future__ import annotations

import importlib
import os
import random
import subprocess
import sys
import typing
from contextlib import contextmanager
from pathlib import Path

import pytest
from fixtures.fake_modal import install_fake_modal
from policyengine_simulation_contract.simulation_worker_classes import (
    SEGMENT_WORKER_CLASS,
    SEGMENT_WORKER_METHOD,
    worker_class_name,
)
from policyengine_simulation_executor.worker_timeouts import (
    UK_SIMULATION_TIMEOUT_SECONDS,
    US_SIMULATION_TIMEOUT_SECONDS,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]
OBSERVABILITY_CONTEXT = {
    "captured_at": "2026-11-27T00:00:00Z",
    "observability_id": "00000000-0000-4000-8000-000000000001",
    "traceparent": "00-00000000000000000000000000000001-0000000000000001-01",
}
SIMULATION_RUN_ID = "00000000-0000-4000-8000-00000000b001"
WORKER_METHOD_NAMES = (
    "run_single_simulation_us",
    "run_single_simulation_uk",
    "run_single_simulation_segment_us",
    "run_single_simulation_segment_uk",
)
# The methods that calculate one part of a split simulation.
SEGMENT_METHOD_NAMES = (
    "run_single_simulation_segment_us",
    "run_single_simulation_segment_uk",
)


def _load_v2_app(monkeypatch):
    install_fake_modal(monkeypatch)
    sys.modules.pop("src.modal.v2_images", None)
    sys.modules.pop("src.modal.v2_app", None)
    return importlib.import_module("src.modal.v2_app")


def _worker_class(v2_app, method_name: str) -> type:
    class_name = worker_class_name(method_name)
    assert class_name is not None, method_name
    return getattr(v2_app, class_name)


def _expected_worker_options(v2_app) -> dict[str, dict]:
    """Each worker's Modal options, set on its class."""
    simulation_worker_resources = {
        "cpu": 8.0,
        "retries": 0,
        # Both simulations of every coordinator call that may run at once;
        # the simulation runs and cliff calculations the simulation service
        # starts directly share these containers.
        "max_containers": 236,
        "secrets": v2_app.report_run_writer_secrets,
    }
    return {
        "run_single_simulation_us": {
            "image": v2_app.us_worker_image,
            "timeout": US_SIMULATION_TIMEOUT_SECONDS,
            # 72 GiB: a state or district run for a year without prebuilt
            # files prepares that year for the whole US local-area dataset.
            "memory": 73728,
            **simulation_worker_resources,
        },
        "run_single_simulation_uk": {
            "image": v2_app.uk_worker_image,
            "timeout": UK_SIMULATION_TIMEOUT_SECONDS,
            "memory": 32768,
            **simulation_worker_resources,
        },
        "run_single_simulation_segment_us": {
            "image": v2_app.us_worker_image,
            # One region group in one process: about one core busy. In
            # production, a container that calculated several years without a
            # prebuilt year file and baseline reached 8.6 GiB (its p99).
            "cpu": 1.0,
            "memory": 12288,
            "timeout": 3600,
            "retries": 0,
            "max_containers": 1000,
            # A segment returns its result to its worker and records nothing.
            "secrets": v2_app.worker_secrets,
        },
        "run_single_simulation_segment_uk": {
            "image": v2_app.uk_worker_image,
            # One UK part in one process, as a US part. Its memory is the
            # largest part's peak measured in task 4.3 · 1 (3,472 MiB), with a
            # quarter more, rounded up to a multiple of 4,096 MiB.
            "cpu": 1.0,
            "memory": 8192,
            "timeout": 3600,
            "retries": 0,
            "max_containers": 1000,
            "secrets": v2_app.worker_secrets,
        },
    }


def test_the_v2_simulation_workers_are_classes_restored_from_memory_snapshots(
    monkeypatch,
) -> None:
    v2_app = _load_v2_app(monkeypatch)
    simulation_classes = {
        worker_class_name(method_name) for method_name in WORKER_METHOD_NAMES
    }

    # The household classes are tested in tests/test_v2_household_worker_classes.py.
    assert {
        class_name: options
        for class_name, options in v2_app.app.cls_calls
        if class_name in simulation_classes
    } == {
        worker_class_name(method_name): {**options, "enable_memory_snapshot": True}
        for method_name, options in _expected_worker_options(v2_app).items()
    }


def test_each_v2_worker_class_defines_the_method_its_callers_name(
    monkeypatch,
) -> None:
    v2_app = _load_v2_app(monkeypatch)
    recorded_methods = v2_app.modal.lifecycle_hooks.methods

    for method_name in WORKER_METHOD_NAMES:
        worker_method = getattr(_worker_class(v2_app, method_name), method_name)
        assert worker_method in recorded_methods
    # A segmented US simulation spawns its segments through this class.
    segment_worker = getattr(v2_app, SEGMENT_WORKER_CLASS)
    assert getattr(segment_worker, SEGMENT_WORKER_METHOD) in recorded_methods


def test_the_v2_app_defines_its_workers_only_as_class_methods(
    monkeypatch,
) -> None:
    v2_app = _load_v2_app(monkeypatch)
    function_names = {name for name, _options in v2_app.app.function_calls}

    # Every caller, the entry service revision kept for rollback included,
    # starts the workers through their classes, so no plain function of a
    # method's name is deployed.
    for method_name in WORKER_METHOD_NAMES:
        assert method_name not in function_names
        assert not hasattr(v2_app, method_name)


def test_each_v2_worker_class_has_one_snapshot_hook_and_one_restore_hook(
    monkeypatch,
) -> None:
    v2_app = _load_v2_app(monkeypatch)

    enter_hooks = v2_app.modal.lifecycle_hooks.enter_hooks
    snapshot_hooks = [method for method, snap in enter_hooks if snap]
    restore_hooks = [method for method, snap in enter_hooks if not snap]
    # The household classes have a snapshot hook of their own
    # (tests/test_v2_household_worker_classes.py); every class shares the
    # restore hook.
    assert len(restore_hooks) == 1
    for method_name in WORKER_METHOD_NAMES:
        worker_class = _worker_class(v2_app, method_name)
        assert worker_class.load_country_models in snapshot_hooks
        assert [
            hook for hook in snapshot_hooks if hasattr(worker_class, hook.__name__)
        ] == [worker_class.load_country_models]
        assert worker_class.reseed_random_after_restore is restore_hooks[0]


def test_the_v2_worker_classes_annotations_resolve_at_run_time(monkeypatch) -> None:
    # Modal reads a class's annotations with typing.get_type_hints, when it
    # deploys the class and when a container starts it, once the class
    # declares a modal.parameter.
    v2_app = _load_v2_app(monkeypatch)

    for method_name in WORKER_METHOD_NAMES:
        type_hints = typing.get_type_hints(_worker_class(v2_app, method_name))
        assert "snapshot_countries" in type_hints


def test_each_v2_worker_class_loads_only_its_own_countrys_models(
    monkeypatch,
) -> None:
    v2_app = _load_v2_app(monkeypatch)
    preloaded_countries: list[tuple[str, ...]] = []
    monkeypatch.setattr(
        v2_app,
        "preload_country_models",
        lambda countries: preloaded_countries.append(tuple(countries)),
    )

    for method_name in WORKER_METHOD_NAMES:
        _worker_class(v2_app, method_name)().load_country_models()

    # Each image holds one country's data. A UK container never imports the
    # US models, so a failed US import can't affect it, and the reverse.
    assert preloaded_countries == [("us",), ("uk",), ("us",), ("uk",)]


def test_importing_the_v2_app_loads_neither_countrys_models() -> None:
    # The snapshot hook loads one country's models only if the app's own
    # import loaded none: .py imports both countries on import unless
    # POLICYENGINE_SKIP_COUNTRY_IMPORTS is set, as the executor sets it.
    probe = (
        "import sys\n"
        "import src.modal.v2_app\n"
        "print(sorted(name for name in sys.modules if name in {\n"
        "    'policyengine_us', 'policyengine_uk',\n"
        "    'policyengine.tax_benefit_models.us',\n"
        "    'policyengine.tax_benefit_models.uk',\n"
        "}))\n"
    )
    # Without the deploy step's inputs, the import reads no cache manifest
    # and checks no app name or bundle values.
    environment = {
        name: value
        for name, value in os.environ.items()
        if name not in {"POLICYENGINE_SKIP_COUNTRY_IMPORTS", "MODAL_APP_NAME"}
        and not name.startswith(("EXPECTED_", "PREBUILT_", "V2_"))
    }

    imported = subprocess.run(
        [sys.executable, "-c", probe],
        cwd=PROJECT_ROOT,
        env=environment,
        capture_output=True,
        text=True,
        check=True,
        timeout=300,
    )

    assert imported.stdout.strip().splitlines()[-1] == "[]"


def test_the_v2_snapshot_hook_configures_no_observability(monkeypatch) -> None:
    v2_app = _load_v2_app(monkeypatch)
    preloads: list[str] = []
    monkeypatch.setattr(
        v2_app, "preload_country_models", lambda _countries: preloads.append("ran")
    )

    def observability_before_the_snapshot(*_arguments, **_keywords):
        # A process identity configured here would be shared by every
        # container restored from the snapshot.
        msg = "observability must be configured per call, after the restore"
        raise AssertionError(msg)

    monkeypatch.setattr(
        v2_app, "init_process_observability", observability_before_the_snapshot
    )

    for method_name in WORKER_METHOD_NAMES:
        _worker_class(v2_app, method_name)().load_country_models()

    # One preload for each worker class's hook.
    assert preloads == ["ran"] * len(WORKER_METHOD_NAMES)


def test_each_restored_v2_container_draws_its_own_random_numbers(monkeypatch) -> None:
    v2_app = _load_v2_app(monkeypatch)
    # Every container restored from one snapshot starts from the random state
    # the snapshot captured, and Python reseeds only after a fork.
    snapshot_state = random.getstate()

    v2_app.SimulationWorkerUS().reseed_random_after_restore()
    first_container_span_id = random.getrandbits(64)
    random.setstate(snapshot_state)
    v2_app.SimulationSegmentWorkerUS().reseed_random_after_restore()
    second_container_span_id = random.getrandbits(64)

    # OpenTelemetry draws span IDs this way, and the database and dataset
    # download retries draw their delays from the same generator.
    assert first_container_span_id != second_container_span_id


class RecordingRuntime:
    """Stands in for the per-call observability runtime."""

    def __init__(self) -> None:
        self.operation_names: list[str] = []
        self.operation_keywords: list[dict] = []
        self.shutdown_calls = 0

    def set_context(self, **_attributes) -> None:
        pass

    def capture_context(self) -> dict:
        return {}

    @contextmanager
    def operation(self, name, **keywords):
        self.operation_names.append(name)
        self.operation_keywords.append(keywords)
        yield

    def shutdown(self) -> None:
        self.shutdown_calls += 1


def _call_worker(monkeypatch, v2_app, worker) -> dict:
    """Call ``worker`` as its callers do; return what it ran and returned."""
    from policyengine_simulation_executor import run_execution

    runtime = RecordingRuntime()
    received_keywords: dict = {}
    monkeypatch.setattr(v2_app, "init_process_observability", lambda **_: runtime)
    monkeypatch.setattr(
        v2_app.modal, "current_function_call_id", lambda: "fc-worker-call"
    )

    def run_single_simulation(payload, context, **keywords):
        received_keywords.update(keywords)
        return {"calculated": payload["role"], "context": context}

    class SegmentResult:
        def model_dump(self, *, mode):
            assert mode == "python"
            return {"calculated": "segment"}

    monkeypatch.setattr(run_execution, "run_single_simulation", run_single_simulation)
    monkeypatch.setattr(
        run_execution, "calculate_segment", lambda *_, **__: SegmentResult()
    )
    if worker.__name__ in SEGMENT_METHOD_NAMES:
        result = worker(
            {"simulation": {"role": "baseline"}, "segment_index": 0},
            observability_context=OBSERVABILITY_CONTEXT,
            simulation_run_id=SIMULATION_RUN_ID,
        )
    else:
        result = worker(
            {"role": "baseline"}, {}, observability_context=OBSERVABILITY_CONTEXT
        )
    return {
        "result": result,
        "operations": runtime.operation_names,
        # The call's own observability context, and for a segment the
        # simulation run it names, reach its operation.
        "operation_keywords": runtime.operation_keywords,
        "shutdown_calls": runtime.shutdown_calls,
        "modal_call_id": received_keywords.get("modal_call_id"),
        "required_country": received_keywords.get("required_country"),
    }


# What each worker's call hands its calculation and returns, with the
# calculation stubbed (``_call_worker``).
EXPECTED_WORKER_CALLS = {
    "run_single_simulation_us": {
        "result": {"calculated": "baseline", "context": {}},
        "modal_call_id": "fc-worker-call",
        "required_country": "us",
    },
    "run_single_simulation_uk": {
        "result": {"calculated": "baseline", "context": {}},
        "modal_call_id": "fc-worker-call",
        "required_country": "uk",
    },
    "run_single_simulation_segment_us": {
        "result": {"calculated": "segment"},
        "modal_call_id": None,
        "required_country": None,
    },
    "run_single_simulation_segment_uk": {
        "result": {"calculated": "segment"},
        "modal_call_id": None,
        "required_country": None,
    },
}


@pytest.mark.parametrize("method_name", WORKER_METHOD_NAMES)
def test_a_v2_worker_class_method_runs_its_worker_once_per_call(
    monkeypatch, method_name
) -> None:
    v2_app = _load_v2_app(monkeypatch)
    worker_instance = _worker_class(v2_app, method_name)()

    through_the_class = _call_worker(
        monkeypatch, v2_app, getattr(worker_instance, method_name)
    )

    expected_call = EXPECTED_WORKER_CALLS[method_name]
    assert through_the_class["result"] == expected_call["result"]
    assert through_the_class["modal_call_id"] == expected_call["modal_call_id"]
    assert through_the_class["required_country"] == expected_call["required_country"]
    assert through_the_class["shutdown_calls"] == 1
    assert len(through_the_class["operations"]) == 1
    (operation_keywords,) = through_the_class["operation_keywords"]
    assert (
        operation_keywords["remote_context"]["observability_id"]
        == (OBSERVABILITY_CONTEXT["observability_id"])
    )
    if method_name in SEGMENT_METHOD_NAMES:
        assert operation_keywords["attributes"]["database_row_id"] == SIMULATION_RUN_ID


@pytest.mark.parametrize(
    "client_version",
    # Development builds and release candidates of 1.6.4 come before it.
    ["1.4.2", "1.6.3", "1.6.4rc1", "not-a-version"],
)
def test_a_v2_deploy_with_a_modal_client_older_than_1_6_4_is_refused(
    monkeypatch, client_version
) -> None:
    # Containers restored from a memory snapshot reload Secret values only
    # from Modal 1.6.4, and each app runs the client that deployed it.
    install_fake_modal(monkeypatch)
    monkeypatch.setattr(sys.modules["modal"], "__version__", client_version)
    sys.modules.pop("src.modal.v2_images", None)
    sys.modules.pop("src.modal.v2_app", None)

    with pytest.raises(RuntimeError, match=r"1\.6\.4") as refused:
        importlib.import_module("src.modal.v2_app")

    assert client_version in str(refused.value)
    # The message says how to deploy this app from the locked environment.
    assert "modal deploy src/modal/v2_app.py" in str(refused.value)
    sys.modules.pop("src.modal.v2_images", None)
    sys.modules.pop("src.modal.v2_app", None)


def test_the_v2_client_check_comes_before_the_cache_manifest_is_read(
    monkeypatch,
) -> None:
    install_fake_modal(monkeypatch)
    monkeypatch.setattr(sys.modules["modal"], "__version__", "1.6.3")
    monkeypatch.setenv("V2_PREBUILT_CACHE_BUCKET", "cache-bucket")
    monkeypatch.setenv("PREBUILT_US_CACHE_MANIFEST_DIGEST", "a" * 64)
    manifest_reads: list[str] = []

    class RecordingCacheStore:
        def __init__(self, bucket_name, **_keywords):
            manifest_reads.append(bucket_name)

        def read_manifest(self, digest):
            manifest_reads.append(digest)

    from policyengine_simulation_executor.prebuilt_cache import store

    monkeypatch.setattr(store, "PrebuiltCacheStore", RecordingCacheStore)
    sys.modules.pop("src.modal.v2_images", None)
    sys.modules.pop("src.modal.v2_app", None)

    with pytest.raises(RuntimeError, match=r"1\.6\.4"):
        importlib.import_module("src.modal.v2_app")

    # A refused deploy reads nothing from the cache bucket.
    assert manifest_reads == []
    sys.modules.pop("src.modal.v2_images", None)
    sys.modules.pop("src.modal.v2_app", None)


def test_a_v2_container_imports_the_app_whatever_the_client_version(
    monkeypatch,
) -> None:
    # Inside a container the client is the one that deployed the app, so the
    # check applies only where the app is deployed or run from.
    install_fake_modal(monkeypatch)
    monkeypatch.setattr(sys.modules["modal"], "__version__", "1.4.2")
    monkeypatch.setattr(sys.modules["modal"], "is_local", lambda: False)
    sys.modules.pop("src.modal.v2_images", None)
    sys.modules.pop("src.modal.v2_app", None)

    v2_app = importlib.import_module("src.modal.v2_app")

    assert v2_app.SimulationWorkerUS is not None
    sys.modules.pop("src.modal.v2_images", None)
    sys.modules.pop("src.modal.v2_app", None)
