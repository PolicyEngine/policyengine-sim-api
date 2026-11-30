"""Typical durations per kind of run, from production run records."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from policyengine_simulation_contract.job_progress import JobExecution, JobStage
from src.modal.runtime_estimate_statistics import (
    ProductionRun,
    compute_runtime_estimates,
)

COMPUTED_AT = datetime(2026, 11, 28, 4, 20, tzinfo=UTC)
MONOLITHIC = JobExecution.MONOLITHIC
SEGMENTED = JobExecution.SEGMENTED


DEFAULT_RUN_FIELDS = {
    "country": "us",
    "region": "state/ca",
    "national_execution": None,
    "duration_seconds": 60.0,
    "queue_seconds": None,
    "stage_seconds": {},
}


def _run(**overrides) -> ProductionRun:
    """Return a 60-second US state run without queue time or stages, or as given."""
    return ProductionRun(**{**DEFAULT_RUN_FIELDS, **overrides})


def _runs(count: int, **fields) -> list[ProductionRun]:
    return [_run(**fields) for _ in range(count)]


def _compute(runs: list[ProductionRun]):
    return compute_runtime_estimates(
        runs,
        computed_at=COMPUTED_AT,
        window_start=COMPUTED_AT - timedelta(days=30),
        window_end=COMPUTED_AT,
    )


def _kinds(computation) -> list[tuple[str, str | None, JobExecution, int]]:
    return [
        (
            estimate.country,
            estimate.region_type,
            estimate.run_type,
            estimate.total.sample_count,
        )
        for estimate in computation.table.estimates
    ]


def test_each_kind_with_enough_runs_and_each_country_get_their_own_figures() -> None:
    """A region type below 20 runs is left to its country's figures."""
    runs = [
        *_runs(25, country="uk", region="uk"),
        *_runs(5, country="uk", region="country/scotland"),
        *_runs(20, country="us", region="us", national_execution="segmented"),
        *_runs(22, country="us", region="state/ny"),
        *_runs(10, country="us", region="us", national_execution="monolithic"),
    ]

    computation = _compute(runs)

    assert _kinds(computation) == [
        ("uk", None, MONOLITHIC, 30),
        ("uk", "national", MONOLITHIC, 25),
        ("us", None, MONOLITHIC, 32),
        ("us", "state", MONOLITHIC, 22),
        ("us", None, SEGMENTED, 20),
        ("us", "national", SEGMENTED, 20),
    ]
    assert computation.counted_run_count == 82
    assert computation.skipped_run_count == 0
    assert computation.table.computed_at == COMPUTED_AT
    assert computation.table.window_start == COMPUTED_AT - timedelta(days=30)
    assert computation.table.window_end == COMPUTED_AT


def test_a_country_and_run_type_with_too_few_runs_get_no_figures() -> None:
    runs = [
        *_runs(19, country="us", region="us", national_execution="segmented"),
        *_runs(20, country="uk", region="uk"),
    ]

    assert _kinds(_compute(runs)) == [
        ("uk", None, MONOLITHIC, 20),
        ("uk", "national", MONOLITHIC, 20),
    ]


def test_the_total_is_the_median_and_interpolated_90th_percentile() -> None:
    runs = [_run(duration_seconds=float(seconds)) for seconds in range(1, 21)]

    (country_estimate, state_estimate) = _compute(runs).table.estimates

    assert state_estimate.region_type == "state"
    assert state_estimate.total.median_seconds == 10.5
    assert state_estimate.total.p90_seconds == 18.1
    assert state_estimate.total.sample_count == 20
    assert country_estimate.total == state_estimate.total


def test_durations_are_rounded_to_hundredths() -> None:
    runs = _runs(20, duration_seconds=61.23456)

    estimate = _compute(runs).table.estimates[0]

    assert estimate.total.median_seconds == 61.23
    assert estimate.total.p90_seconds == 61.23


def test_the_90th_percentile_is_never_below_the_median_after_rounding() -> None:
    """Interpolating equal values can land just below them and then round down."""
    runs = _runs(21, duration_seconds=0.455)

    estimate = _compute(runs).table.estimates[0]

    assert estimate.total.median_seconds == 0.46
    assert estimate.total.p90_seconds == 0.46


def test_raw_and_resolved_region_codes_are_the_same_kind() -> None:
    """A request value and its resolved code classify alike, as the gateway reads."""
    runs = [
        *_runs(5, region="state/CA"),
        *_runs(5, region="ca"),
        *_runs(5, region=" State/ny "),
        *_runs(5, region="state/ut"),
        *_runs(10, region="us", national_execution="monolithic"),
        *_runs(10, region=None, national_execution="monolithic"),
        *_runs(5, region="", national_execution="monolithic"),
        *_runs(5, region="US", national_execution="monolithic"),
    ]

    assert _kinds(_compute(runs)) == [
        ("us", None, MONOLITHIC, 50),
        ("us", "national", MONOLITHIC, 30),
        ("us", "state", MONOLITHIC, 20),
    ]


def test_runs_with_no_national_execution_are_one_piece() -> None:
    runs = [
        *_runs(20, region="us", national_execution=None),
        *_runs(20, region="us", national_execution="segmented"),
    ]

    assert _kinds(_compute(runs)) == [
        ("us", None, MONOLITHIC, 20),
        ("us", "national", MONOLITHIC, 20),
        ("us", None, SEGMENTED, 20),
        ("us", "national", SEGMENTED, 20),
    ]


def test_runs_that_name_no_known_kind_or_duration_are_skipped_and_counted() -> None:
    runs = [
        *_runs(20, country="uk", region="uk"),
        _run(country="ca", region="ca"),
        _run(country=None, region="us"),
        _run(country="uk", region="us"),
        _run(country="us", region="us", national_execution="fan_out"),
        _run(duration_seconds=None),
        _run(duration_seconds=-1.0),
    ]

    computation = _compute(runs)

    assert computation.counted_run_count == 20
    assert computation.skipped_run_count == 6
    assert _kinds(computation) == [
        ("uk", None, MONOLITHIC, 20),
        ("uk", "national", MONOLITHIC, 20),
    ]


def test_a_region_with_an_empty_type_is_skipped_not_published() -> None:
    """A code starting with a slash names an empty type, which no estimate takes."""
    runs = [*_runs(20, region="state/ca"), *_runs(20, region=" /ca")]

    computation = _compute(runs)

    assert computation.skipped_run_count == 20
    assert _kinds(computation) == [
        ("us", None, MONOLITHIC, 20),
        ("us", "state", MONOLITHIC, 20),
    ]


def test_each_stage_gets_the_median_and_90th_percentile_of_its_runs() -> None:
    runs = [
        _run(
            stage_seconds={
                JobStage.LOADING_DATA: float(seconds),
                JobStage.BASELINE: 2.0 * seconds,
                JobStage.OUTPUTS: 1.0,
            }
        )
        for seconds in range(1, 21)
    ]

    estimate = _compute(runs).table.estimates[1]

    assert set(estimate.stages) == {
        JobStage.LOADING_DATA,
        JobStage.BASELINE,
        JobStage.OUTPUTS,
    }
    assert estimate.stages[JobStage.LOADING_DATA].median_seconds == 10.5
    assert estimate.stages[JobStage.LOADING_DATA].p90_seconds == 18.1
    assert estimate.stages[JobStage.BASELINE].median_seconds == 21.0
    assert estimate.stages[JobStage.BASELINE].sample_count == 20
    assert estimate.stages[JobStage.OUTPUTS].median_seconds == 1.0


def test_a_stage_measured_in_too_few_runs_is_left_out() -> None:
    runs = [
        *_runs(19, stage_seconds={JobStage.BASELINE: 30.0, JobStage.OUTPUTS: 1.0}),
        _run(stage_seconds={JobStage.BASELINE: 30.0}),
    ]

    estimate = _compute(runs).table.estimates[1]

    assert set(estimate.stages) == {JobStage.BASELINE}


def test_with_enough_queue_times_the_figures_come_from_the_queued_runs() -> None:
    """The total then runs from submission, and queue time is its first stage."""
    runs = [
        *_runs(
            20,
            duration_seconds=50.0,
            queue_seconds=10.0,
            stage_seconds={JobStage.BASELINE: 40.0},
        ),
        # A budget-window batch's years carry no queue time.
        *_runs(5, duration_seconds=1000.0, stage_seconds={JobStage.BASELINE: 900.0}),
    ]

    estimate = _compute(runs).table.estimates[1]

    assert estimate.includes_queue_time is True
    assert estimate.total.median_seconds == 60.0
    assert estimate.total.sample_count == 20
    assert estimate.stages[JobStage.QUEUED].median_seconds == 10.0
    assert estimate.stages[JobStage.QUEUED].sample_count == 20
    assert estimate.stages[JobStage.BASELINE].median_seconds == 40.0


def test_with_too_few_queue_times_the_total_is_the_workers_time() -> None:
    runs = [
        *_runs(19, duration_seconds=50.0, queue_seconds=10.0),
        *_runs(6, duration_seconds=50.0),
    ]

    estimate = _compute(runs).table.estimates[1]

    assert estimate.includes_queue_time is False
    assert estimate.total.median_seconds == 50.0
    assert estimate.total.sample_count == 25
    assert JobStage.QUEUED not in estimate.stages


def test_no_runs_give_an_empty_table() -> None:
    computation = _compute([])

    assert computation.table.estimates == ()
    assert computation.counted_run_count == 0
