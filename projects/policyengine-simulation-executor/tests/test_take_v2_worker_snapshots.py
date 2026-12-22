"""Tests for the deployment step that starts the v2 worker classes' containers.

``take_v2_worker_snapshots`` calls ``describe_container_start`` six times on
each of ``SimulationWorkerUS``, ``SimulationWorkerUK``,
``SimulationSegmentWorkerUS`` and ``SimulationSegmentWorkerUK`` of the app
just deployed, so Modal starts their
containers, and takes their memory snapshots, before the first report. Modal
is replaced by fake lookups: under pytest, ``import modal`` in the module
finds ``src/modal`` (see ``[tool.pyright]`` in ``pyproject.toml``).
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from src.modal.utils import take_v2_worker_snapshots as snapshots

APPLICATION_NAME = "policyengine-simulation-v2-py6-25-2"
ENVIRONMENT = "main"
WORKER_CLASS_NAMES = (
    "SimulationWorkerUS",
    "SimulationWorkerUK",
    "SimulationSegmentWorkerUS",
    "SimulationSegmentWorkerUK",
)


def _bundle_version() -> str:
    return snapshots.load_installed_bundle().bundle.policyengine_version


class FakeClock:
    """Stands in for ``time.monotonic``; a fake call's wait moves it on."""

    def __init__(self) -> None:
        self.now = 1_000.0

    def __call__(self) -> float:
        return self.now


class FakeCall:
    """Stands in for one spawned ``modal.FunctionCall``.

    ``get`` records its timeout, moves the clock on by ``seconds_to_answer``
    (at most the timeout), and returns ``answer``, or raises ``error``.
    """

    def __init__(self, modal_fakes: FakeModal, class_name: str, index: int) -> None:
        self.modal_fakes = modal_fakes
        self.class_name = class_name
        self.index = index
        self.answer: object = {
            "modal_task_id": f"ta-{class_name}-{index}",
            "container_start": "took_snapshot"
            if index == 0
            else ("restored_from_snapshot"),
            "policyengine_version": _bundle_version(),
        }
        self.error: BaseException | None = None
        self.seconds_to_answer = 0.0
        self.timeouts: list[float | None] = []

    def get(self, timeout: float | None = None) -> object:
        self.timeouts.append(timeout)
        self.modal_fakes.events.append(("get", self.class_name, self.index))
        waited = self.seconds_to_answer
        if timeout is not None and waited > timeout:
            self.modal_fakes.clock.now += timeout
            msg = "no answer in time"
            raise TimeoutError(msg)
        self.modal_fakes.clock.now += waited
        if self.error is not None:
            raise self.error
        return self.answer


class FakeModal:
    """Stands in for ``modal``: looks up fake classes, and records each event."""

    def __init__(self) -> None:
        self.clock = FakeClock()
        self.lookups: list[tuple[str, str, str]] = []
        self.events: list[tuple[str, str, int]] = []
        self.calls: dict[str, list[FakeCall]] = {}
        self.Cls = SimpleNamespace(from_name=self.from_name)

    def from_name(
        self, application_name: str, class_name: str, *, environment_name: str
    ):
        self.lookups.append((application_name, class_name, environment_name))
        calls = self.calls.setdefault(class_name, [])

        def spawn() -> FakeCall:
            call = FakeCall(self, class_name, len(calls))
            calls.append(call)
            self.events.append(("spawn", class_name, call.index))
            return call

        worker = SimpleNamespace(describe_container_start=SimpleNamespace(spawn=spawn))
        return lambda: worker


@pytest.fixture
def modal_fakes(monkeypatch) -> FakeModal:
    fakes = FakeModal()
    monkeypatch.setattr(snapshots, "modal", fakes)
    monkeypatch.setattr(snapshots, "monotonic", fakes.clock)
    return fakes


def _change_one_call(modal_fakes: FakeModal, class_name: str, index: int, change):
    """Make the call ``index`` of ``class_name`` behave as ``change`` sets it."""
    # Wrap the current lookup, so a test can change several calls.
    original_from_name = modal_fakes.Cls.from_name

    def from_name(application_name, looked_up_class, *, environment_name):
        make_worker = original_from_name(
            application_name, looked_up_class, environment_name=environment_name
        )
        worker = make_worker()
        spawn = worker.describe_container_start.spawn

        def changed_spawn():
            call = spawn()
            if looked_up_class == class_name and call.index == index:
                change(call)
            return call

        worker.describe_container_start = SimpleNamespace(spawn=changed_spawn)
        return lambda: worker

    modal_fakes.Cls = SimpleNamespace(from_name=from_name)


def _run_main(monkeypatch) -> int:
    """Run the command as the deploy step does; return its exit status."""
    monkeypatch.setattr(
        "sys.argv",
        [
            "take_v2_worker_snapshots",
            "--environment",
            ENVIRONMENT,
            "--application-name",
            APPLICATION_NAME,
        ],
    )
    try:
        snapshots.main()
    except SystemExit as exit_request:
        return int(exit_request.code or 0)
    return 0


def test_every_worker_class_is_called_six_times_before_any_answer_is_awaited(
    modal_fakes, monkeypatch, capsys
):
    exit_status = _run_main(monkeypatch)

    assert exit_status == 0
    assert modal_fakes.lookups == [
        (APPLICATION_NAME, class_name, ENVIRONMENT) for class_name in WORKER_CLASS_NAMES
    ]
    spawns = [event for event in modal_fakes.events if event[0] == "spawn"]
    assert spawns == [
        ("spawn", class_name, index)
        for class_name in WORKER_CLASS_NAMES
        for index in range(6)
    ]
    # All 24 calls start before the step waits for the first answer.
    first_wait = next(
        position
        for position, event in enumerate(modal_fakes.events)
        if event[0] == "get"
    )
    assert first_wait == len(spawns)
    output = capsys.readouterr().out
    for class_name in WORKER_CLASS_NAMES:
        for index in range(6):
            assert f"ta-{class_name}-{index}" in output
    assert "took_snapshot" in output
    assert "restored_from_snapshot" in output
    assert _bundle_version() in output
    assert "::error::" not in output
    assert "::warning::" not in output


def test_the_calls_share_one_deadline_of_the_classes_shortest_time_limit(
    modal_fakes, monkeypatch
):
    # Each answer takes 100 seconds, so each wait gets what is left of 3,600:
    # the part workers' time limit, since the UK worker waits for its parts.
    def answer_after_100_seconds(call):
        call.seconds_to_answer = 100.0

    for class_name in WORKER_CLASS_NAMES:
        _change_one_call(modal_fakes, class_name, 0, answer_after_100_seconds)
    exit_status = _run_main(monkeypatch)

    assert snapshots.DEADLINE_SECONDS == 3_600
    assert exit_status == 0
    timeouts = [
        call.timeouts[0]
        for class_name in WORKER_CLASS_NAMES
        for call in modal_fakes.calls[class_name]
    ]
    # Only the first call of each class takes 100 seconds to answer; every
    # call waits until the one deadline, not for 3,600 seconds of its own.
    assert timeouts[0] == pytest.approx(3_600.0)
    assert timeouts[6] == pytest.approx(3_500.0)
    assert timeouts[12] == pytest.approx(3_400.0)
    assert timeouts[18] == pytest.approx(3_300.0)
    assert timeouts[23] == pytest.approx(3_200.0)


@pytest.mark.parametrize("class_name", WORKER_CLASS_NAMES)
def test_a_failed_call_makes_the_exit_status_1(
    modal_fakes, monkeypatch, capsys, class_name
):
    def fail(call):
        call.error = RuntimeError("container failed to start")

    _change_one_call(modal_fakes, class_name, 2, fail)

    exit_status = _run_main(monkeypatch)

    assert exit_status == 1
    output = capsys.readouterr().out
    assert "::error::" in output
    assert class_name in output
    assert "container failed to start" in output
    # Every other call was still waited for and printed.
    waited = [event for event in modal_fakes.events if event[0] == "get"]
    assert len(waited) == 24


def test_a_call_that_does_not_answer_by_the_deadline_makes_the_exit_status_1(
    modal_fakes, monkeypatch, capsys
):
    def answer_too_late(call):
        call.seconds_to_answer = 3_601.0

    _change_one_call(modal_fakes, "SimulationWorkerUK", 0, answer_too_late)

    exit_status = _run_main(monkeypatch)

    assert exit_status == 1
    output = capsys.readouterr().out
    assert "::error::" in output
    assert "SimulationWorkerUK" in output
    # Once the deadline has passed, each later call is only polled.
    later_timeouts = [
        call.timeouts[0]
        for class_name in WORKER_CLASS_NAMES[1:]
        for call in modal_fakes.calls[class_name]
    ][1:]
    assert later_timeouts == [0.0] * 17


def test_an_answer_naming_another_py_version_makes_the_exit_status_1(
    modal_fakes, monkeypatch, capsys
):
    def answer_from_another_version(call):
        call.answer = {**call.answer, "policyengine_version": "0.0.1"}

    _change_one_call(
        modal_fakes, "SimulationSegmentWorkerUS", 4, answer_from_another_version
    )

    exit_status = _run_main(monkeypatch)

    assert exit_status == 1
    output = capsys.readouterr().out
    assert "::error::" in output
    assert "0.0.1" in output


@pytest.mark.parametrize(
    "answer",
    [
        None,
        {"container_start": "took_snapshot"},
        {
            "modal_task_id": "ta-1",
            "container_start": "warm",
            "policyengine_version": "set below",
        },
    ],
)
def test_an_answer_of_another_shape_makes_the_exit_status_1(
    modal_fakes, monkeypatch, capsys, answer
):
    def answer_otherwise(call):
        if isinstance(answer, dict) and "policyengine_version" in answer:
            call.answer = {**answer, "policyengine_version": _bundle_version()}
        else:
            call.answer = answer

    _change_one_call(modal_fakes, "SimulationWorkerUS", 1, answer_otherwise)

    exit_status = _run_main(monkeypatch)

    assert exit_status == 1
    assert "::error::" in capsys.readouterr().out


def test_a_container_started_without_a_snapshot_prints_a_warning_and_passes(
    modal_fakes, monkeypatch, capsys
):
    def answer_without_snapshot(call):
        call.answer = {**call.answer, "container_start": "no_snapshot"}

    _change_one_call(modal_fakes, "SimulationWorkerUS", 0, answer_without_snapshot)

    exit_status = _run_main(monkeypatch)

    assert exit_status == 0
    output = capsys.readouterr().out
    warnings = [line for line in output.splitlines() if "::warning::" in line]
    assert len(warnings) == 1, output
    [warning] = warnings
    assert "SimulationWorkerUS" in warning
    assert "ta-SimulationWorkerUS-0" in warning
    assert "no_snapshot" in warning


def test_fewer_than_six_containers_for_a_class_prints_a_warning_and_passes(
    modal_fakes, monkeypatch, capsys
):
    # One container answered two of the UK worker's calls.
    def answer_from_the_first_container(call):
        call.answer = {**call.answer, "modal_task_id": "ta-SimulationWorkerUK-0"}

    _change_one_call(
        modal_fakes, "SimulationWorkerUK", 5, answer_from_the_first_container
    )

    exit_status = _run_main(monkeypatch)

    assert exit_status == 0
    output = capsys.readouterr().out
    warnings = [line for line in output.splitlines() if "::warning::" in line]
    assert len(warnings) == 1, output
    [warning] = warnings
    assert "SimulationWorkerUK" in warning
    assert "5 distinct containers" in warning
