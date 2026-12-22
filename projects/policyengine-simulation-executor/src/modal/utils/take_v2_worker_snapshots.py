"""Start the deployed v2 simulation worker classes' containers before any report.

Modal takes a class's memory snapshot only when it starts a container of the
class, and a snapshot is specific to the machine type, so after a deployment
the first reports would wait for Modal to load the models and take it. This
command calls ``describe_container_start`` (in ``src/modal/v2_app.py``) six
times on each of ``SimulationWorkerUS``, ``SimulationWorkerUK``,
``SimulationSegmentWorkerUS`` and ``SimulationSegmentWorkerUK`` of the
application just deployed, all 24 calls at once. Each call holds its
container for 300 seconds before it answers, so the queued calls of a class
need containers of their own, and each new container takes a snapshot or
restores from one.

It waits for every answer within one deadline, prints each container's start
and .py version, and exits 1 when a call fails, doesn't answer in time, gives
an answer of another shape or names a .py version other than the bundle's.
A container that started without a snapshot, or fewer than six containers for
a class, prints a GitHub warning without failing the deployment.
"""

from __future__ import annotations

import argparse
from collections import defaultdict
from time import monotonic

import modal
from policyengine_simulation_contract.simulation_worker_classes import (
    SEGMENT_WORKER_CLASS,
    UK_SEGMENT_WORKER_CLASS,
)
from policyengine_simulation_executor.installed_bundle import load_installed_bundle
from src.modal.container_calls import ContainerStart
from src.modal.v2_worker_resources import (
    SEGMENT_WORKER_RESOURCES,
    UK_SEGMENT_WORKER_RESOURCES,
    UK_SIMULATION_WORKER_RESOURCES,
    US_SIMULATION_WORKER_RESOURCES,
)

WORKER_CLASS_NAMES = (
    "SimulationWorkerUS",
    "SimulationWorkerUK",
    SEGMENT_WORKER_CLASS,
    UK_SEGMENT_WORKER_CLASS,
)
CONTAINER_START_METHOD = "describe_container_start"
# Modal's memory snapshot guide says a snapshot is specific to the machine
# type, and that a CPU-only function needs about six snapshots for full
# coverage.
CALLS_PER_CLASS = 6
# The classes' shortest time limit, which Modal also applies to a container's
# start, since they set no startup_timeout: 3,600 seconds, the part workers'.
# Each call holds its container for 300 seconds before it answers, so a
# container has to start within 3,300 seconds for its call to answer in time.
DEADLINE_SECONDS = min(
    resources["timeout"]
    for resources in (
        US_SIMULATION_WORKER_RESOURCES,
        UK_SIMULATION_WORKER_RESOURCES,
        SEGMENT_WORKER_RESOURCES,
        UK_SEGMENT_WORKER_RESOURCES,
    )
)
_CONTAINER_STARTS = frozenset(start.value for start in ContainerStart)


def _spawn_calls(
    environment: str, application_name: str
) -> list[tuple[str, modal.FunctionCall]]:
    """Spawn every class's calls without waiting; return each with its class."""
    spawned: list[tuple[str, modal.FunctionCall]] = []
    for class_name in WORKER_CLASS_NAMES:
        worker_class = modal.Cls.from_name(
            application_name, class_name, environment_name=environment
        )
        container_start_method = getattr(worker_class(), CONTAINER_START_METHOD)
        spawned.extend(
            (class_name, container_start_method.spawn())
            for _call in range(CALLS_PER_CLASS)
        )
    return spawned


def _print(message: str) -> None:
    """Print ``message`` at once: the step runs for minutes, its output piped."""
    print(message, flush=True)


def _answer_problem(answer: object, expected_version: str) -> str | None:
    """Return what is wrong with a call's answer, or None for a valid one."""
    if not isinstance(answer, dict):
        return f"answered {answer!r}, not a description of its container"
    task_id = answer.get("modal_task_id")
    if not isinstance(task_id, str) or not task_id:
        return f"answered no container task ID: {answer!r}"
    if answer.get("container_start") not in _CONTAINER_STARTS:
        return f"answered an unknown container start: {answer!r}"
    version = answer.get("policyengine_version")
    if version != expected_version:
        return f"runs .py {version!r}, not the bundle's {expected_version}"
    return None


def take_worker_snapshots(environment: str, application_name: str) -> bool:
    """Call each worker class's containers; return whether every call succeeded.

    Prints a line for each answer, a GitHub error for each failed, late or
    invalid call, and a GitHub warning for each container that started
    without a snapshot and for each class that fewer than six containers
    answered.
    """
    expected_version = load_installed_bundle().bundle.policyengine_version
    spawned = _spawn_calls(environment, application_name)
    deadline = monotonic() + DEADLINE_SECONDS
    task_ids_by_class: dict[str, set[str]] = defaultdict(set)
    succeeded = True
    for position, (class_name, call) in enumerate(spawned):
        label = (
            f"{class_name} call {position % CALLS_PER_CLASS + 1} of {CALLS_PER_CLASS}"
        )
        try:
            # Once the deadline has passed, a call is only polled.
            answer = call.get(timeout=max(0.0, deadline - monotonic()))
        except Exception as error:  # noqa: BLE001  # every failure of one call is reported, then the others are waited for
            _print(f"::error::{label} failed: {type(error).__name__}: {error}")
            succeeded = False
            continue
        problem = _answer_problem(answer, expected_version)
        if problem is not None:
            _print(f"::error::{label} {problem}")
            succeeded = False
            continue
        task_id = answer["modal_task_id"]
        container_start = answer["container_start"]
        task_ids_by_class[class_name].add(task_id)
        _print(
            f"{label}: container {task_id} {container_start}, .py {expected_version}"
        )
        if container_start == ContainerStart.NO_SNAPSHOT:
            _print(
                f"::warning::{label}: container {task_id} started without a "
                "memory snapshot (no_snapshot)"
            )
    for class_name in WORKER_CLASS_NAMES:
        container_count = len(task_ids_by_class[class_name])
        if container_count < CALLS_PER_CLASS:
            _print(
                f"::warning::{class_name}: {container_count} distinct containers "
                f"answered its {CALLS_PER_CLASS} calls"
            )
    return succeeded


def main() -> None:
    """Call the deployed worker classes; exit 1 if any call fails."""
    parser = argparse.ArgumentParser(
        description="Start the deployed v2 worker classes' containers and snapshots",
    )
    parser.add_argument("--environment", required=True)
    parser.add_argument("--application-name", required=True)
    arguments = parser.parse_args()
    if not take_worker_snapshots(arguments.environment, arguments.application_name):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
