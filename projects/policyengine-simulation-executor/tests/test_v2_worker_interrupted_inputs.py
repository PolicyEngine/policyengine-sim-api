"""A v2 simulation worker whose input is interrupted stops its container taking inputs.

Modal runs a worker container's inputs one after another in one Python
process. Modal's cancellation raises ``InputCancellation`` at whatever
statement the input is running, and when that statement is an import, the
process can be left with a module half set up: on 2026-11-21 a US segment
container went on to fail every later input with
``module 'policyengine_core.parameters' has no attribute 'ParameterNode'``.
After an input ends in such an interruption, a worker asks Modal to send its
container no more inputs (``modal.experimental.stop_fetching_inputs``), so the
next input starts in a new container. An ordinary error or a success keeps the
container, and so does a preemption (``KeyboardInterrupt``), after which Modal
shuts the container down itself.
"""

from __future__ import annotations

import importlib
import logging
import sys
from contextlib import contextmanager
from typing import TYPE_CHECKING

import pytest
from fixtures.fake_modal import install_fake_modal
from policyengine_simulation_contract.stage12_simulation_workers import (
    SEGMENT_WORKER_METHOD,
    worker_class_name,
)

if TYPE_CHECKING:
    from collections.abc import Callable

WORKER_METHOD_NAMES = (
    "run_single_simulation_us",
    "run_single_simulation_uk",
    "run_single_simulation_segment_us",
)
# Each worker runs as a method of its Modal class, and as a plain function of
# the same name for callers on code from before the classes.
WORKER_ENTRY_POINTS = [
    pytest.param(
        method_name,
        called_through,
        id=f"{method_name}-{called_through.replace(' ', '-')}",
    )
    for method_name in WORKER_METHOD_NAMES
    for called_through in ("class method", "plain function")
]


class InputCancelledForTest(BaseException):
    """Stands in for Modal's InputCancellation, a BaseException but not an Exception."""


class RecordingRuntime:
    """Stands in for the per-call observability runtime."""

    def __init__(self) -> None:
        self.shutdown_calls = 0

    def set_context(self, **_attributes) -> None:
        pass

    def capture_context(self) -> dict:
        return {}

    @contextmanager
    def operation(self, _name, **_keywords):
        yield

    def shutdown(self) -> None:
        self.shutdown_calls += 1


def _load_v2_app(monkeypatch):
    install_fake_modal(monkeypatch)
    sys.modules.pop("src.modal.v2_images", None)
    sys.modules.pop("src.modal.v2_app", None)
    return importlib.import_module("src.modal.v2_app")


def _worker(v2_app, method_name: str, called_through: str) -> Callable[..., dict]:
    if called_through == "plain function":
        return getattr(v2_app, method_name)
    class_name = worker_class_name(method_name)
    assert class_name is not None, method_name
    return getattr(getattr(v2_app, class_name)(), method_name)


def _run_one_input(
    monkeypatch,
    v2_app,
    worker: Callable[..., dict],
    calculation: Callable[[], dict],
    runtime: RecordingRuntime | None = None,
) -> tuple[dict, RecordingRuntime]:
    """Run one input through ``worker``, whose calculation is ``calculation``.

    Returns the worker's result and its observability runtime, ``runtime``
    if given; raises what the worker raises.
    """
    from policyengine_simulation_executor import stage12_runtime

    if runtime is None:
        runtime = RecordingRuntime()
    monkeypatch.setattr(v2_app, "init_process_observability", lambda **_: runtime)
    monkeypatch.setattr(
        v2_app.modal, "current_function_call_id", lambda: "fc-worker-call"
    )

    class SegmentResult:
        def __init__(self, calculated: dict) -> None:
            self.calculated = calculated

        def model_dump(self, *, mode):
            assert mode == "python"
            return self.calculated

    monkeypatch.setattr(
        stage12_runtime,
        "run_single_simulation",
        lambda *_arguments, **_keywords: calculation(),
    )
    monkeypatch.setattr(
        stage12_runtime,
        "calculate_segment",
        lambda *_arguments, **_keywords: SegmentResult(calculation()),
    )
    return _call_worker(worker), runtime


def _call_worker(worker: Callable[..., dict]) -> dict:
    """Call ``worker`` with one input of the kind its callers send."""
    if worker.__name__ == SEGMENT_WORKER_METHOD:
        return worker({"simulation": {"role": "baseline"}, "segment_index": 0})
    return worker({"role": "baseline"}, {})


def _calculation_raising(error: BaseException) -> Callable[[], dict]:
    def calculation() -> dict:
        raise error

    return calculation


@pytest.mark.parametrize(("method_name", "called_through"), WORKER_ENTRY_POINTS)
@pytest.mark.parametrize(
    "interruption",
    [
        pytest.param(
            InputCancelledForTest("Input was cancelled by user"), id="cancellation"
        ),
        pytest.param(SystemExit(1), id="system-exit"),
    ],
)
def test_an_interrupted_input_stops_its_container_fetching_inputs(
    monkeypatch, method_name, called_through, interruption
) -> None:
    v2_app = _load_v2_app(monkeypatch)
    input_fetching = v2_app.modal.experimental.input_fetching

    with pytest.raises(type(interruption)) as raised:
        _run_one_input(
            monkeypatch,
            v2_app,
            _worker(v2_app, method_name, called_through),
            _calculation_raising(interruption),
        )

    # The input still ends in its own interruption, so Modal records it as
    # cancelled; its container then takes no further input.
    assert raised.value is interruption
    assert input_fetching.stop_requests == 1


@pytest.mark.parametrize(("method_name", "called_through"), WORKER_ENTRY_POINTS)
def test_an_input_failing_with_an_error_keeps_its_container_fetching_inputs(
    monkeypatch, method_name, called_through
) -> None:
    v2_app = _load_v2_app(monkeypatch)
    input_fetching = v2_app.modal.experimental.input_fetching
    error = LookupError("calculation failed")

    with pytest.raises(LookupError) as raised:
        _run_one_input(
            monkeypatch,
            v2_app,
            _worker(v2_app, method_name, called_through),
            _calculation_raising(error),
        )

    assert raised.value is error
    assert input_fetching.stop_requests == 0


@pytest.mark.parametrize(("method_name", "called_through"), WORKER_ENTRY_POINTS)
def test_a_successful_input_keeps_its_container_fetching_inputs(
    monkeypatch, method_name, called_through
) -> None:
    v2_app = _load_v2_app(monkeypatch)
    input_fetching = v2_app.modal.experimental.input_fetching

    result, runtime = _run_one_input(
        monkeypatch,
        v2_app,
        _worker(v2_app, method_name, called_through),
        lambda: {"calculated": True},
    )

    assert result == {"calculated": True}
    assert runtime.shutdown_calls == 1
    assert input_fetching.stop_requests == 0


@pytest.mark.parametrize(("method_name", "called_through"), WORKER_ENTRY_POINTS)
def test_a_preempted_input_keeps_its_container_fetching_inputs(
    monkeypatch, method_name, called_through
) -> None:
    # Modal preempts a container by raising KeyboardInterrupt in the running
    # input, shuts the container down, and runs the input again in another.
    v2_app = _load_v2_app(monkeypatch)
    input_fetching = v2_app.modal.experimental.input_fetching
    preemption = KeyboardInterrupt()

    with pytest.raises(KeyboardInterrupt) as raised:
        _run_one_input(
            monkeypatch,
            v2_app,
            _worker(v2_app, method_name, called_through),
            _calculation_raising(preemption),
        )

    assert raised.value is preemption
    assert input_fetching.stop_requests == 0


@pytest.mark.parametrize("method_name", WORKER_METHOD_NAMES)
def test_a_failed_stop_request_still_ends_the_input_in_its_cancellation(
    monkeypatch, caplog, method_name
) -> None:
    v2_app = _load_v2_app(monkeypatch)
    input_fetching = v2_app.modal.experimental.input_fetching
    input_fetching.stop_error = RuntimeError("ContainerStop request failed")
    cancellation = InputCancelledForTest("Input was cancelled by user")
    caplog.set_level(logging.WARNING)

    with pytest.raises(InputCancelledForTest) as raised:
        _run_one_input(
            monkeypatch,
            v2_app,
            _worker(v2_app, method_name, "class method"),
            _calculation_raising(cancellation),
        )

    assert raised.value is cancellation
    assert input_fetching.stop_requests == 1
    [warning] = [
        record
        for record in caplog.records
        if record.name == "src.modal.interrupted_inputs"
        and record.levelno == logging.WARNING
    ]
    assert warning.interruption == "InputCancelledForTest"
    # Passed through log_extra, as the repository's logging rule requires.
    assert warning.policyengine_attributes == {"interruption": "InputCancelledForTest"}
    assert warning.exc_info is not None
    assert warning.exc_info[1] is input_fetching.stop_error


@pytest.mark.parametrize(("method_name", "called_through"), WORKER_ENTRY_POINTS)
def test_an_input_interrupted_while_its_telemetry_starts_stops_its_container(
    monkeypatch, method_name, called_through
) -> None:
    # The first input of a container restored from the memory snapshot
    # imports the telemetry libraries while it sets up its call's
    # observability, so a cancellation can stop those imports partway.
    v2_app = _load_v2_app(monkeypatch)
    input_fetching = v2_app.modal.experimental.input_fetching
    cancellation = InputCancelledForTest("Input was cancelled by user")

    def start_telemetry(**_options) -> RecordingRuntime:
        raise cancellation

    monkeypatch.setattr(v2_app, "init_process_observability", start_telemetry)

    with pytest.raises(InputCancelledForTest) as raised:
        _call_worker(_worker(v2_app, method_name, called_through))

    assert raised.value is cancellation
    assert input_fetching.stop_requests == 1


@pytest.mark.parametrize(("method_name", "called_through"), WORKER_ENTRY_POINTS)
def test_an_input_interrupted_while_its_telemetry_shuts_down_stops_its_container(
    monkeypatch, method_name, called_through
) -> None:
    v2_app = _load_v2_app(monkeypatch)
    input_fetching = v2_app.modal.experimental.input_fetching
    cancellation = InputCancelledForTest("Input was cancelled by user")

    class RuntimeCancelledWhileShuttingDown(RecordingRuntime):
        def shutdown(self) -> None:
            super().shutdown()
            raise cancellation

    with pytest.raises(InputCancelledForTest) as raised:
        _run_one_input(
            monkeypatch,
            v2_app,
            _worker(v2_app, method_name, called_through),
            lambda: {"calculated": True},
            runtime=RuntimeCancelledWhileShuttingDown(),
        )

    assert raised.value is cancellation
    assert input_fetching.stop_requests == 1
