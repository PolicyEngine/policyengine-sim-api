"""Tests for the runtime estimate fields of a running job's status."""

from datetime import UTC, datetime

import pytest
from policyengine_simulation_contract.gateway_models import JobStatusResponse
from policyengine_simulation_contract.job_progress import (
    JobExecution,
    JobProgressRecord,
    JobStage,
)
from policyengine_simulation_contract.job_status_estimates import (
    job_estimate_fields,
)
from policyengine_simulation_contract.runtime_estimates import (
    DurationEstimate,
    RuntimeEstimate,
)

SUBMITTED = "2026-11-28T12:00:00+00:00"
ANSWERED_AT = datetime(2026, 11, 28, 12, 3, 0, tzinfo=UTC)
SAMPLE_COUNT = 400


def _duration(median_seconds: float, p90_seconds: float | None = None):
    return DurationEstimate(
        median_seconds=median_seconds,
        p90_seconds=median_seconds if p90_seconds is None else p90_seconds,
        sample_count=SAMPLE_COUNT,
    )


def _segmented_estimate(*, with_queue: bool = True) -> RuntimeEstimate:
    stages = {
        JobStage.LOADING_DATA: _duration(30.0),
        JobStage.SIMULATING: _duration(510.0),
        JobStage.OUTPUTS: _duration(30.0),
    }
    if with_queue:
        stages[JobStage.QUEUED] = _duration(30.0)
    return RuntimeEstimate(
        country="us",
        region_type="national",
        run_type=JobExecution.SEGMENTED,
        includes_queue_time=with_queue,
        total=_duration(600.0, 900.0),
        stages=stages,
    )


def _simulating_record(**overrides) -> JobProgressRecord:
    values = {
        "stage": JobStage.SIMULATING,
        "execution": JobExecution.SEGMENTED,
        "started_at": "2026-11-28T12:00:30Z",
        "stage_started_at": "2026-11-28T12:01:00Z",
    }
    return JobProgressRecord.model_validate({**values, **overrides})


class TestRunningJobEstimateFields:
    def test__a_queued_job_reports_the_expected_and_elapsed_times(self):
        fields = job_estimate_fields(
            record=None,
            submitted_at=SUBMITTED,
            estimate=_segmented_estimate(),
            answered_at=ANSWERED_AT,
        )

        assert fields == {
            "expected_duration_seconds": 600.0,
            "expected_duration_p90_seconds": 900.0,
            "stage_expected_seconds": 30.0,
            "elapsed_seconds": 180.0,
            # A queued job's stage started when it was submitted.
            "stage_elapsed_seconds": 180.0,
            "estimate_sample_count": SAMPLE_COUNT,
            # 30 of 600 seconds pass in the queue: loading data starts at 5%.
            "progress": 0,
            "progress_max": 4,
        }

    def test__a_running_job_reports_its_current_stage(self):
        fields = job_estimate_fields(
            record=_simulating_record(),
            submitted_at=SUBMITTED,
            estimate=_segmented_estimate(),
            answered_at=ANSWERED_AT,
        )

        assert fields["stage_expected_seconds"] == 510.0
        assert fields["elapsed_seconds"] == 180.0
        assert fields["stage_elapsed_seconds"] == 120.0
        # 60 of 600 seconds pass before simulating, 570 before outputs.
        assert fields["progress"] == 10
        assert fields["progress_max"] == 94

    def test__the_last_stage_stops_below_100(self):
        fields = job_estimate_fields(
            record=_simulating_record(stage=JobStage.OUTPUTS),
            submitted_at=SUBMITTED,
            estimate=_segmented_estimate(),
            answered_at=ANSWERED_AT,
        )

        assert fields["progress"] == 95
        assert fields["progress_max"] == 99

    def test__elapsed_times_are_rounded_to_hundredths(self):
        fields = job_estimate_fields(
            record=_simulating_record(),
            submitted_at=SUBMITTED,
            estimate=_segmented_estimate(),
            answered_at=datetime(2026, 11, 28, 12, 3, 0, 123456, tzinfo=UTC),
        )

        assert fields["elapsed_seconds"] == 180.12
        assert fields["stage_elapsed_seconds"] == 120.12

    def test__a_stage_start_after_the_answer_counts_as_no_time(self):
        # The worker's clock and the gateway's can differ.
        record = _simulating_record(stage_started_at="2026-11-28T12:03:02Z")

        fields = job_estimate_fields(
            record=record,
            submitted_at=SUBMITTED,
            estimate=_segmented_estimate(),
            answered_at=ANSWERED_AT,
        )

        assert fields["stage_elapsed_seconds"] == 0.0

    def test__without_a_queue_median_the_queue_keeps_its_fixed_percents(self):
        fields = job_estimate_fields(
            record=None,
            submitted_at=SUBMITTED,
            estimate=_segmented_estimate(with_queue=False),
            answered_at=ANSWERED_AT,
        )

        assert "stage_expected_seconds" not in fields
        assert fields["progress"] == 0
        assert fields["progress_max"] == 2
        assert fields["expected_duration_seconds"] == 600.0

    def test__a_run_type_missing_a_stage_median_keeps_the_fixed_percents(self):
        # Production monolithic runs record no reform stage.
        estimate = RuntimeEstimate(
            country="uk",
            region_type="national",
            run_type=JobExecution.MONOLITHIC,
            includes_queue_time=False,
            total=_duration(245.0, 405.0),
            stages={
                JobStage.LOADING_DATA: _duration(55.0),
                JobStage.BASELINE: _duration(91.0),
                JobStage.OUTPUTS: _duration(1.0),
            },
        )
        record = _simulating_record(
            stage=JobStage.BASELINE, execution=JobExecution.MONOLITHIC
        )

        fields = job_estimate_fields(
            record=record,
            submitted_at=SUBMITTED,
            estimate=estimate,
            answered_at=ANSWERED_AT,
        )

        assert "progress" not in fields
        assert "progress_max" not in fields
        assert fields["stage_expected_seconds"] == 91.0
        assert fields["expected_duration_seconds"] == 245.0
        assert fields["estimate_sample_count"] == SAMPLE_COUNT

    def test__an_unreadable_submission_time_gives_no_elapsed_times(self):
        fields = job_estimate_fields(
            record=None,
            submitted_at="not a time",
            estimate=_segmented_estimate(),
            answered_at=ANSWERED_AT,
        )

        assert "elapsed_seconds" not in fields
        assert "stage_elapsed_seconds" not in fields
        assert fields["expected_duration_seconds"] == 600.0

    def test__a_duration_that_is_not_finite_is_left_out(self):
        # The table model accepts an infinite duration, which JSON can't carry.
        estimate = _segmented_estimate().model_copy(
            update={
                "total": DurationEstimate(
                    median_seconds=600.0,
                    p90_seconds=float("inf"),
                    sample_count=SAMPLE_COUNT,
                )
            }
        )

        fields = job_estimate_fields(
            record=None,
            submitted_at=SUBMITTED,
            estimate=estimate,
            answered_at=ANSWERED_AT,
        )

        assert "expected_duration_p90_seconds" not in fields
        assert fields["expected_duration_seconds"] == 600.0

    @pytest.mark.parametrize(
        "record",
        [None, _simulating_record(), _simulating_record(stage=JobStage.OUTPUTS)],
    )
    def test__fields_are_valid_public_status_fields(self, record):
        fields = job_estimate_fields(
            record=record,
            submitted_at=SUBMITTED,
            estimate=_segmented_estimate(),
            answered_at=ANSWERED_AT,
        )

        status = JobStatusResponse.model_validate({"status": "running", **fields})

        assert status.model_dump(mode="json", exclude_none=True) == {
            "status": "running",
            **fields,
        }
