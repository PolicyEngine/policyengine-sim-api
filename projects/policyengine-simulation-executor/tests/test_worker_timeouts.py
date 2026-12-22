"""API v2's Modal timeouts leave room for their longest artifact writes.

An artifact write (``ArtifactStore.upload_bytes``) starts new requests until
its retry deadline, and the last request may run its whole request timeout,
so a write whose requests all stall while sending takes up to the sum of the
two (issue #1145). The workers write two such files after calls that can
last their whole length, so each worker's Modal timeout must hold those calls,
the worker's own work and two longest writes. A file over 8 MiB, such as a US
nationwide worker's output file, is sent as a resumable upload, whose opening
request and file request each get the deadline, so its longest write is twice
as long. A report run's coordinator writes no file after its wait for the
workers: it records the report's result in the result tables.

The own-work figures were measured in production from 2026-11-18 to
2026-11-29 (Cloud Trace, 100 segmented US workers and 61 coordinators).
"""

from policyengine_simulation_executor import artifact_store
from policyengine_simulation_executor.worker_timeouts import (
    REPORT_FINISHING_OWN_WORK_SECONDS,
    SIMULATION_WAIT_TIMEOUT_SECONDS,
)
from test_v2_app import _load, declared_modal_options

# A segmented US worker's time outside its region-group calls and its input
# and output writes: loading, dispatching the calls and merging their results.
LONGEST_SEGMENTED_US_WORKER_OWN_WORK_SECONDS = 59
# A coordinator's time after its child wait: reading the workers' output
# files, aggregating them and recording the result.
LONGEST_COORDINATOR_FINISHING_WORK_SECONDS = 13
# The longest UK worker call in production from 2026-10-29 to 2026-11-27.
LONGEST_UK_WORKER_CALL_SECONDS = 421


def _longest_artifact_write_seconds() -> int:
    return (
        artifact_store.UPLOAD_RETRY_DEADLINE_SECONDS
        + artifact_store.UPLOAD_REQUEST_TIMEOUT_SECONDS
    )


def _longest_resumable_artifact_write_seconds() -> int:
    """Return the longest write of a file over 8 MiB, sent as a resumable upload.

    Its opening request and its file request each get the retry deadline.
    """
    return 2 * _longest_artifact_write_seconds()


def _function_timeouts(monkeypatch) -> dict[str, int]:
    """Return each Modal function's timeout, and each worker class's by its method."""
    return {
        name: options["timeout"]
        for name, options in declared_modal_options(_load(monkeypatch)).items()
    }


def test_a_segmented_us_worker_has_room_for_its_calls_and_two_longest_writes(
    monkeypatch,
):
    timeouts = _function_timeouts(monkeypatch)

    # With the national build of about 100,000 households a US nationwide
    # output file is about 11 MB, over the 8 MiB a single request sends, so it
    # is a resumable upload. Its input file is small, but both writes are
    # counted as resumable uploads, for margin.
    assert timeouts["run_single_simulation_us"] >= (
        timeouts["run_single_simulation_segment_us"]
        + LONGEST_SEGMENTED_US_WORKER_OWN_WORK_SECONDS
        + 2 * _longest_resumable_artifact_write_seconds()
    )


def test_a_segmented_uk_worker_has_room_for_its_calls_and_two_longest_writes(
    monkeypatch,
):
    # A UK-wide simulation's worker waits for its parts, as a whole-US one
    # waits for its region groups. Its own work (loading, starting the parts
    # and merging them) is not measured yet; the US figure stands for it.
    timeouts = _function_timeouts(monkeypatch)

    assert timeouts["run_single_simulation_uk"] >= (
        timeouts["run_single_simulation_segment_uk"]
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


def test_a_coordinator_has_room_for_its_child_wait_and_its_finishing_work_only(
    monkeypatch,
):
    timeouts = _function_timeouts(monkeypatch)

    assert timeouts["coordinate_report"] == (
        SIMULATION_WAIT_TIMEOUT_SECONDS + REPORT_FINISHING_OWN_WORK_SECONDS
    )
    assert timeouts["coordinate_report"] == 6_000
    assert REPORT_FINISHING_OWN_WORK_SECONDS >= (
        LONGEST_COORDINATOR_FINISHING_WORK_SECONDS
    )
