"""Stage 12's Modal timeouts leave room for their longest artifact writes.

An artifact write (``ArtifactStore.upload_bytes``) starts new requests until
its retry deadline, and the last request may run its whole request timeout,
so a write whose requests all stall while sending takes up to the sum of the
two (issue #1145). The workers and the coordinator write two such files after
waits that can last their whole length, so each Modal timeout must hold those
waits, the function's own work and two longest writes.

The own-work figures were measured in production from 2026-11-18 to
2026-11-29 (Cloud Trace, 100 segmented US workers and 61 coordinators).
"""

import importlib
import sys

from fixtures.fake_modal import install_fake_modal
from policyengine_simulation_executor import artifact_store
from policyengine_simulation_executor.stage12_timeouts import (
    PRODUCTION_RESULT_WAIT_TIMEOUT_SECONDS,
    SIMULATION_WAIT_TIMEOUT_SECONDS,
)

# A segmented US worker's time outside its region-group calls and its input
# and output writes: loading, dispatching the calls and merging their results.
LONGEST_SEGMENTED_US_WORKER_OWN_WORK_SECONDS = 59
# A coordinator's time after its child wait, outside its aggregate write and
# the step that waits for API v1's result and writes the comparison file.
LONGEST_COORDINATOR_FINISHING_WORK_SECONDS = 13
# The longest UK worker call in production from 2026-10-29 to 2026-11-27.
LONGEST_UK_WORKER_CALL_SECONDS = 421


def _longest_artifact_write_seconds() -> int:
    return (
        artifact_store.UPLOAD_RETRY_DEADLINE_SECONDS
        + artifact_store.UPLOAD_REQUEST_TIMEOUT_SECONDS
    )


def _function_timeouts(monkeypatch) -> dict[str, int]:
    install_fake_modal(monkeypatch)
    sys.modules.pop("src.modal.v2_images", None)
    sys.modules.pop("src.modal.v2_app", None)
    v2_app = importlib.import_module("src.modal.v2_app")
    return {name: options["timeout"] for name, options in v2_app.app.function_calls}


def test_a_segmented_us_worker_has_room_for_its_calls_and_two_longest_writes(
    monkeypatch,
):
    timeouts = _function_timeouts(monkeypatch)

    assert timeouts["run_single_simulation_us"] >= (
        timeouts["run_single_simulation_segment_us"]
        + LONGEST_SEGMENTED_US_WORKER_OWN_WORK_SECONDS
        + 2 * _longest_artifact_write_seconds()
    )


def test_a_uk_worker_has_room_for_its_longest_call_and_two_longest_writes(
    monkeypatch,
):
    timeouts = _function_timeouts(monkeypatch)

    assert timeouts["run_single_simulation_uk"] >= (
        LONGEST_UK_WORKER_CALL_SECONDS + 2 * _longest_artifact_write_seconds()
    )


def test_the_coordinator_waits_for_the_longest_worker(monkeypatch):
    timeouts = _function_timeouts(monkeypatch)

    longest_worker_timeout = max(
        timeouts["run_single_simulation_us"],
        timeouts["run_single_simulation_uk"],
    )

    assert longest_worker_timeout == SIMULATION_WAIT_TIMEOUT_SECONDS


def test_a_coordinator_has_room_for_both_waits_and_two_longest_writes(monkeypatch):
    timeouts = _function_timeouts(monkeypatch)

    assert timeouts["coordinate_report"] >= (
        SIMULATION_WAIT_TIMEOUT_SECONDS
        + PRODUCTION_RESULT_WAIT_TIMEOUT_SECONDS
        + LONGEST_COORDINATOR_FINISHING_WORK_SECONDS
        + 2 * _longest_artifact_write_seconds()
    )
