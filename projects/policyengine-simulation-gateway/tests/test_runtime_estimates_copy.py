"""The gateway's in-memory copy of the runtime estimate table."""

import contextlib
import logging
from datetime import UTC, datetime, timedelta

import pytest
from policyengine_simulation_contract.job_progress import JobExecution, JobStage
from policyengine_simulation_contract.runtime_estimates import (
    DurationEstimate,
    RuntimeEstimate,
    RuntimeEstimateTable,
)
from policyengine_simulation_gateway.runtime_estimates_copy import (
    TABLE_REFRESH_INTERVAL,
    RuntimeEstimateTableCopy,
)
from policyengine_simulation_observability.stages import Stage

NOW = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)


class SpanRecordingRuntime:
    """Record the name of each span the copy opens."""

    def __init__(self):
        self.span_names = []

    def span(self, name, *args, **kwargs):
        self.span_names.append(name)
        return contextlib.nullcontext()


RUNTIME = SpanRecordingRuntime()


def _table(*, computed_at: datetime = NOW) -> RuntimeEstimateTable:
    duration = DurationEstimate(median_seconds=60.0, p90_seconds=90.0, sample_count=40)
    return RuntimeEstimateTable(
        computed_at=computed_at,
        window_start=computed_at - timedelta(days=30),
        window_end=computed_at,
        estimates=(
            RuntimeEstimate(
                country="uk",
                region_type=None,
                run_type=JobExecution.MONOLITHIC,
                includes_queue_time=False,
                total=duration,
                stages={JobStage.LOADING_DATA: duration},
            ),
        ),
    )


class CountingTableReader:
    """Return the next of ``results`` on each read, raising it if it is an error."""

    def __init__(self, *results):
        self.results = list(results)
        self.reads = 0

    def __call__(self):
        self.reads += 1
        result = self.results.pop(0) if len(self.results) > 1 else self.results[0]
        if isinstance(result, Exception):
            raise result
        return result


class ManualMonotonicClock:
    def __init__(self):
        self.seconds = 1000.0

    def __call__(self):
        return self.seconds

    def advance(self, interval: timedelta) -> None:
        self.seconds += interval.total_seconds()


@pytest.fixture
def clock():
    return ManualMonotonicClock()


def test__the_table_is_read_once_per_refresh_interval(clock):
    table = _table()
    reader = CountingTableReader(table)
    table_copy = RuntimeEstimateTableCopy(read=reader, clock=clock)

    first = table_copy.current(now=NOW, runtime=RUNTIME)
    clock.advance(TABLE_REFRESH_INTERVAL - timedelta(seconds=1))
    second = table_copy.current(now=NOW, runtime=RUNTIME)

    assert first == second == table
    assert reader.reads == 1
    assert timedelta(minutes=10) == TABLE_REFRESH_INTERVAL


def test__the_table_is_read_again_after_the_refresh_interval(clock):
    newer_table = _table(computed_at=NOW + timedelta(hours=1))
    reader = CountingTableReader(_table(), newer_table)
    table_copy = RuntimeEstimateTableCopy(read=reader, clock=clock)

    table_copy.current(now=NOW, runtime=RUNTIME)
    clock.advance(TABLE_REFRESH_INTERVAL)

    assert table_copy.current(now=NOW, runtime=RUNTIME) == newer_table
    assert reader.reads == 2


def test__no_stored_table_gives_none(clock):
    table_copy = RuntimeEstimateTableCopy(read=CountingTableReader(None), clock=clock)

    assert table_copy.current(now=NOW, runtime=RUNTIME) is None


def test__a_failed_read_gives_none_logs_a_warning_and_waits_to_retry(clock, caplog):
    reader = CountingTableReader(ConnectionError("modal unavailable"))
    table_copy = RuntimeEstimateTableCopy(read=reader, clock=clock)

    with caplog.at_level(logging.WARNING):
        first = table_copy.current(now=NOW, runtime=RUNTIME)
        second = table_copy.current(now=NOW, runtime=RUNTIME)

    assert first is None
    assert second is None
    assert reader.reads == 1
    assert "Runtime estimates unavailable: ConnectionError" in caplog.text
    assert "modal unavailable" not in caplog.text


def test__a_failed_refresh_leaves_no_table_until_the_next_read(clock):
    table = _table()
    reader = CountingTableReader(table, ValueError("not a table"), table)
    table_copy = RuntimeEstimateTableCopy(read=reader, clock=clock)

    table_copy.current(now=NOW, runtime=RUNTIME)
    clock.advance(TABLE_REFRESH_INTERVAL)
    after_failure = table_copy.current(now=NOW, runtime=RUNTIME)
    clock.advance(TABLE_REFRESH_INTERVAL)

    assert after_failure is None
    assert table_copy.current(now=NOW, runtime=RUNTIME) == table
    assert reader.reads == 3


def test__a_table_older_than_three_days_counts_as_missing(clock):
    computed_at = NOW - timedelta(days=3, seconds=1)
    table_copy = RuntimeEstimateTableCopy(
        read=CountingTableReader(_table(computed_at=computed_at)), clock=clock
    )

    assert table_copy.current(now=NOW, runtime=RUNTIME) is None
    assert table_copy.current(now=NOW - timedelta(seconds=2), runtime=RUNTIME)


def test__the_read_is_timed_by_its_registered_stage(clock):
    runtime = SpanRecordingRuntime()
    table_copy = RuntimeEstimateTableCopy(read=CountingTableReader(None), clock=clock)

    table_copy.current(now=NOW, runtime=runtime)
    table_copy.current(now=NOW, runtime=runtime)

    assert runtime.span_names == [Stage.MODAL_RUNTIME_ESTIMATES_READ.value]
