"""The v2 app's household calculations: Modal classes restored from memory snapshots.

``HouseholdWorkerUS.calculate_household_us`` and
``HouseholdWorkerUK.calculate_household_uk`` start from a memory snapshot
taken with the country's household model loaded. The plain functions of the
same names stay, without snapshots and keeping no container running, for
callers deployed before the classes.
"""

from __future__ import annotations

import atexit
import importlib
import random
import sys
import typing

import pytest
from conftest import NoOpObservabilityRuntime
from fixtures.fake_modal import install_fake_modal
from policyengine_simulation_contract.household_execution import (
    household_worker_class_name,
)

HOUSEHOLD_METHOD_NAMES = ("calculate_household_us", "calculate_household_uk")
COUNTRY_BY_METHOD = {"calculate_household_us": "us", "calculate_household_uk": "uk"}
MIN_CONTAINERS = "HOUSEHOLD_FUNCTION_MIN_CONTAINERS"
SCALEDOWN_WINDOW = "HOUSEHOLD_FUNCTION_SCALEDOWN_WINDOW_SECONDS"
# The Modal task IDs of the container that takes the snapshot and of a
# container restored from it.
SNAPSHOT_TASK_ID = "ta-01SNAPSHOTTING"
RESTORED_TASK_ID = "ta-01RESTORED"


def _household_payload(country: str) -> dict:
    return {
        "calculation_id": "00000000-0000-4000-8000-0000000000c1",
        "country": country,
        "year": "2026",
        "household": {"people": {"you": {"age": {"2026": 40}}}},
        "policy": {"parameters": {}},
        "bundle": {
            "policyengine_version": "6.7.5",
            "core_package_version": "3.0.0",
            "country_package_name": f"policyengine-{country}",
            "country_package_version": "1.0.0",
            "bundle_manifest_sha256": "a" * 64,
        },
    }


class _SucceededOutcome:
    """A household calculation's outcome, as the household code returns it."""

    def model_dump(self, *, mode):
        assert mode == "json"
        return {"status": "succeeded"}


class _AttributeRecordingRuntime(NoOpObservabilityRuntime):
    """Keeps every attribute a call sets on its operation, in order."""

    def __init__(self) -> None:
        self.contexts: list[dict[str, object]] = []

    def set_context(self, **attributes: object) -> None:
        self.contexts.append(attributes)

    def shutdown(self) -> None:
        return None


@pytest.fixture
def v2_app(monkeypatch):
    """Import the v2 app afresh, as a new container does, with production's settings."""
    install_fake_modal(monkeypatch)
    monkeypatch.setenv(MIN_CONTAINERS, "1")
    monkeypatch.setenv(SCALEDOWN_WINDOW, "600")
    monkeypatch.delenv("MODAL_TASK_ID", raising=False)
    monkeypatch.delenv("MODAL_ENABLE_SNAP_RESTORE", raising=False)
    sys.modules.pop("src.modal.v2_images", None)
    sys.modules.pop("src.modal.v2_app", None)
    yield importlib.import_module("src.modal.v2_app")
    # Later tests import the module without these settings.
    sys.modules.pop("src.modal.v2_images", None)
    sys.modules.pop("src.modal.v2_app", None)


def _household_class(v2_app, method_name: str) -> type:
    class_name = household_worker_class_name(method_name)
    assert class_name is not None, method_name
    return getattr(v2_app, class_name)


def _expected_household_options(v2_app) -> dict[str, object]:
    """Return the options each household class and plain function share."""
    return {
        "image": v2_app.household_image,
        "cpu": 2.0,
        # 4 GiB reserved, up to 16 GiB, for large households with axes.
        "memory": (4096, 16384),
        "timeout": 900,
        "retries": 0,
        "max_containers": 20,
        # Only the Modal worker role's database URL, to record the row a call
        # names; no bucket, Hugging Face or comparison secret.
        "secrets": [v2_app.modal_worker_database_secret],
    }


def test_the_household_calculations_are_classes_restored_from_memory_snapshots(
    v2_app,
) -> None:
    declared_classes = dict(v2_app.app.cls_calls)

    for method_name in HOUSEHOLD_METHOD_NAMES:
        assert declared_classes.get(household_worker_class_name(method_name)) == {
            **_expected_household_options(v2_app),
            # The deploy's container minimum and idle window go to the
            # classes, which the simulation service calls.
            "min_containers": 1,
            "scaledown_window": 600,
            "enable_memory_snapshot": True,
        }


def test_each_household_class_defines_the_method_the_manifest_names(v2_app) -> None:
    recorded_methods = v2_app.modal.lifecycle_hooks.methods

    for method_name in HOUSEHOLD_METHOD_NAMES:
        household_method = getattr(_household_class(v2_app, method_name), method_name)
        assert household_method in recorded_methods


def test_the_plain_household_functions_stay_without_running_containers(
    v2_app,
) -> None:
    # Callers deployed before the classes, such as the simulation service's
    # revision kept for rollback, still call the plain functions, so they
    # stay; the classes keep the environment's running containers.
    declared_functions = dict(v2_app.app.function_calls)

    for method_name in HOUSEHOLD_METHOD_NAMES:
        assert declared_functions.get(method_name) == {
            **_expected_household_options(v2_app),
            "min_containers": 0,
        }
        assert callable(getattr(v2_app, method_name))


def test_each_household_class_has_its_own_snapshot_hook_and_the_shared_restore_hook(
    v2_app,
) -> None:
    enter_hooks = v2_app.modal.lifecycle_hooks.enter_hooks
    snapshot_hooks = [method for method, snap in enter_hooks if snap]
    restore_hooks = [method for method, snap in enter_hooks if not snap]

    assert len(restore_hooks) == 1
    for method_name in HOUSEHOLD_METHOD_NAMES:
        household_class = _household_class(v2_app, method_name)
        assert household_class.load_household_model in snapshot_hooks
        assert household_class.reseed_random_after_restore is restore_hooks[0]
        # The simulation workers' hook loads .py's models and their datasets'
        # code; a household container loads only its household model.
        assert not hasattr(household_class, "load_country_models")


def test_the_household_classes_annotations_resolve_at_run_time(v2_app) -> None:
    # Modal reads a class's annotations with typing.get_type_hints.
    for method_name in HOUSEHOLD_METHOD_NAMES:
        type_hints = typing.get_type_hints(_household_class(v2_app, method_name))
        assert "snapshot_country" in type_hints


def test_each_household_class_loads_only_its_own_countrys_household_model(
    v2_app, monkeypatch
) -> None:
    loaded: list[tuple[str, str]] = []
    monkeypatch.setattr(
        v2_app,
        "load_household_model_before_snapshot",
        lambda country, *, application_name: loaded.append((country, application_name)),
    )

    for method_name in HOUSEHOLD_METHOD_NAMES:
        _household_class(v2_app, method_name)().load_household_model()

    assert loaded == [("us", v2_app.APP_NAME), ("uk", v2_app.APP_NAME)]


def test_the_household_snapshot_hook_configures_no_observability(
    v2_app, monkeypatch
) -> None:
    loaded: list[str] = []
    monkeypatch.setattr(
        v2_app,
        "load_household_model_before_snapshot",
        lambda country, **_keywords: loaded.append(country),
    )

    def observability_before_the_snapshot(*_arguments, **_keywords):
        # A runtime built before the snapshot would hold threads and
        # connections a restored container doesn't have.
        msg = "observability must be configured in a call, after the restore"
        raise AssertionError(msg)

    monkeypatch.setattr(
        v2_app, "init_process_observability", observability_before_the_snapshot
    )

    for method_name in HOUSEHOLD_METHOD_NAMES:
        _household_class(v2_app, method_name)().load_household_model()

    assert loaded == ["us", "uk"]


def test_each_restored_household_container_draws_its_own_random_numbers(
    v2_app,
) -> None:
    snapshot_state = random.getstate()

    v2_app.HouseholdWorkerUS().reseed_random_after_restore()
    first_container_span_id = random.getrandbits(64)
    random.setstate(snapshot_state)
    v2_app.HouseholdWorkerUK().reseed_random_after_restore()
    second_container_span_id = random.getrandbits(64)

    assert first_container_span_id != second_container_span_id


@pytest.mark.parametrize("method_name", HOUSEHOLD_METHOD_NAMES)
def test_a_household_method_runs_the_same_call_as_the_plain_function(
    v2_app, monkeypatch, method_name
) -> None:
    calls: list[tuple[tuple, dict]] = []

    def run_household_call(*arguments, **keywords):
        calls.append((arguments, keywords))
        return {"status": "succeeded", "call": len(calls)}

    monkeypatch.setattr(v2_app, "run_household_call", run_household_call)
    container_runtime = _AttributeRecordingRuntime()
    monkeypatch.setattr(
        v2_app, "init_process_observability", lambda **_: container_runtime
    )
    # The container's runtime is shut down when Python exits; not in a test.
    monkeypatch.setattr(atexit, "register", lambda handler: handler)
    monkeypatch.setattr(v2_app.modal, "current_function_call_id", lambda: "fc-call")
    country = COUNTRY_BY_METHOD[method_name]
    names = {
        "observability_context": None,
        "household_job_id": None,
        "household_report_run_id": "00000000-0000-4000-8000-0000000000ab",
        "household_run_calculation_id": None,
    }

    method = getattr(_household_class(v2_app, method_name)(), method_name)
    method_result = method(_household_payload(country), **names)
    function_result = getattr(v2_app, method_name)(_household_payload(country), **names)

    assert method_result == {"status": "succeeded", "call": 1}
    assert function_result == {"status": "succeeded", "call": 2}
    method_call, function_call = calls
    assert method_call == function_call
    arguments, keywords = method_call
    assert arguments == (country, _household_payload(country))
    assert keywords["application_name"] == v2_app.APP_NAME
    assert keywords["household_report_run_id"] == names["household_report_run_id"]


def _record_household_calls(v2_app, monkeypatch) -> _AttributeRecordingRuntime:
    """Calculate nothing, and give the container a recording runtime."""
    from policyengine_simulation_executor import household_calculation

    runtime = _AttributeRecordingRuntime()
    monkeypatch.setattr(v2_app, "init_process_observability", lambda **_: runtime)
    # The container's runtime is shut down when Python exits; not in a test.
    monkeypatch.setattr(atexit, "register", lambda handler: handler)
    monkeypatch.setattr(
        household_calculation,
        "calculate_household",
        lambda *_, **__: _SucceededOutcome(),
    )
    monkeypatch.setattr(
        v2_app, "load_household_model_before_snapshot", lambda *_, **__: None
    )
    return runtime


def _container_attributes(runtime: _AttributeRecordingRuntime) -> list[dict]:
    return [
        context
        for context in runtime.contexts
        if {"container_start", "container_call_number"} <= context.keys()
    ]


@pytest.mark.parametrize("method_name", HOUSEHOLD_METHOD_NAMES)
def test_household_calls_report_how_their_container_started_and_their_number(
    v2_app, monkeypatch, method_name
) -> None:
    runtime = _record_household_calls(v2_app, monkeypatch)
    country = COUNTRY_BY_METHOD[method_name]
    # Modal sets the flag in a container it snapshots, before the hook runs.
    monkeypatch.setenv("MODAL_ENABLE_SNAP_RESTORE", "1")
    monkeypatch.setenv("MODAL_TASK_ID", SNAPSHOT_TASK_ID)
    household_worker = _household_class(v2_app, method_name)()
    household_worker.load_household_model()
    method = getattr(household_worker, method_name)

    method(_household_payload(country))
    # A container restored from the snapshot has its own task ID.
    monkeypatch.setenv("MODAL_TASK_ID", RESTORED_TASK_ID)
    method(_household_payload(country))

    assert _container_attributes(runtime) == [
        {"container_start": "took_snapshot", "container_call_number": 1},
        {"container_start": "restored_from_snapshot", "container_call_number": 2},
    ]


def test_a_plain_household_function_call_reports_no_snapshot(
    v2_app, monkeypatch
) -> None:
    runtime = _record_household_calls(v2_app, monkeypatch)
    monkeypatch.setenv("MODAL_ENABLE_SNAP_RESTORE", "1")
    monkeypatch.setenv("MODAL_TASK_ID", SNAPSHOT_TASK_ID)

    # A plain function has no snapshot hook.
    v2_app.calculate_household_uk(_household_payload("uk"))

    assert _container_attributes(runtime) == [
        {"container_start": "no_snapshot", "container_call_number": 1}
    ]


def test_the_container_attributes_are_set_before_the_household_is_calculated(
    v2_app, monkeypatch
) -> None:
    from policyengine_simulation_executor import household_calculation

    runtime = _record_household_calls(v2_app, monkeypatch)
    attributes_when_calculating: list[list[dict]] = []

    def calculate(*_arguments, **_keywords):
        attributes_when_calculating.append(_container_attributes(runtime))
        return _SucceededOutcome()

    monkeypatch.setattr(household_calculation, "calculate_household", calculate)
    household_worker = v2_app.HouseholdWorkerUS()
    household_worker.load_household_model()

    household_worker.calculate_household_us(_household_payload("us"))

    # So a call that fails or is stopped still carries them.
    assert attributes_when_calculating == [
        [{"container_start": "no_snapshot", "container_call_number": 1}]
    ]
