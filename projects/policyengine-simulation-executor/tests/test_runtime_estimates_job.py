"""One scheduled run: read, compute, and replace the stored table only on success."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from src.modal.runtime_estimate_statistics import ProductionRun
from src.modal.runtime_estimates_job import (
    NoRuntimeEstimatesError,
    refresh_runtime_estimates,
)

NOW = datetime(2026, 11, 28, 4, 20, tzinfo=UTC)


def _state_runs(count: int) -> list[ProductionRun]:
    return [
        ProductionRun(
            country="us",
            region="state/ca",
            national_execution=None,
            duration_seconds=60.0,
            queue_seconds=None,
            stage_seconds={},
        )
        for _ in range(count)
    ]


class RecordingRunReader:
    def __init__(self, runs: list[ProductionRun] | Exception) -> None:
        self.runs = runs
        self.windows: list[tuple[datetime, datetime]] = []

    def __call__(
        self, *, window_start: datetime, window_end: datetime
    ) -> list[ProductionRun]:
        self.windows.append((window_start, window_end))
        if isinstance(self.runs, Exception):
            raise self.runs
        return self.runs


def _operation_records(records: list[dict]) -> list[dict]:
    return [
        record
        for record in records
        if record.get("event.name") == "operation.completed"
        and record.get("operation.name") == "runtime_estimates_computation"
    ]


def test_a_run_publishes_the_table_of_the_last_thirty_days(
    recorded_observability_runtime,
) -> None:
    runtime, records = recorded_observability_runtime
    read_runs = RecordingRunReader(_state_runs(20))
    written_tables = []

    summary = refresh_runtime_estimates(
        read_runs=read_runs,
        write_table=written_tables.append,
        runtime=runtime,
        now=NOW,
    )

    assert read_runs.windows == [(NOW - timedelta(days=30), NOW)]
    (table,) = written_tables
    assert table.computed_at == NOW
    assert [
        (estimate.country, estimate.region_type) for estimate in table.estimates
    ] == [("us", None), ("us", "state")]
    assert summary == {
        "computed_at": "2026-11-28T04:20:00+00:00",
        "run_count": 20,
        "skipped_run_count": 0,
        "estimate_count": 2,
    }
    (operation,) = _operation_records(records)
    assert operation["outcome"] == "success"
    assert operation["attributes"]["runtime_estimate_run_count"] == 20
    assert operation["attributes"]["runtime_estimate_skipped_run_count"] == 0
    assert operation["attributes"]["runtime_estimate_count"] == 2


def test_a_failed_read_keeps_the_stored_table_and_records_the_failure(
    recorded_observability_runtime,
) -> None:
    runtime, records = recorded_observability_runtime
    written_tables = []

    with pytest.raises(RuntimeError, match="BigQuery refused the query"):
        refresh_runtime_estimates(
            read_runs=RecordingRunReader(RuntimeError("BigQuery refused the query")),
            write_table=written_tables.append,
            runtime=runtime,
            now=NOW,
        )

    assert written_tables == []
    (operation,) = _operation_records(records)
    assert operation["outcome"] == "error"
    assert operation["severity"] == "ERROR"


def test_runs_that_give_no_estimate_keep_the_stored_table(
    recorded_observability_runtime,
) -> None:
    """An empty result means a broken query or log, not that no job ran."""
    runtime, records = recorded_observability_runtime
    written_tables = []

    with pytest.raises(NoRuntimeEstimatesError):
        refresh_runtime_estimates(
            read_runs=RecordingRunReader(_state_runs(19)),
            write_table=written_tables.append,
            runtime=runtime,
            now=NOW,
        )

    assert written_tables == []
    (operation,) = _operation_records(records)
    assert operation["outcome"] == "error"
    assert operation["attributes"]["runtime_estimate_run_count"] == 19


def test_a_failed_write_is_recorded_as_a_failure(
    recorded_observability_runtime,
) -> None:
    runtime, records = recorded_observability_runtime

    def failing_write(_table) -> None:
        msg = "Modal Dict unavailable"
        raise ConnectionError(msg)

    with pytest.raises(ConnectionError):
        refresh_runtime_estimates(
            read_runs=RecordingRunReader(_state_runs(20)),
            write_table=failing_write,
            runtime=runtime,
            now=NOW,
        )

    (operation,) = _operation_records(records)
    assert operation["outcome"] == "error"
