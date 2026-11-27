"""Tests for client-visible job stage fields."""

from datetime import UTC, datetime

import pytest
from policyengine_simulation_contract.gateway_models import JobStatusResponse
from policyengine_simulation_contract.job_progress import (
    JOB_PROGRESS_CAPABILITY_VERSION,
    RUNNING_PROGRESS_CAP,
    STAGE_PROGRESS_FLOOR,
    JobExecution,
    JobProgressRecord,
    JobSegmentProgress,
    JobStage,
    job_progress_fields,
    job_queue_seconds,
    measured_stage_progress_floors,
    stage_progress_floor,
    stage_progress_max,
    supported_job_progress_capability,
)
from policyengine_simulation_contract.job_progress_state import (
    JOB_PROGRESS_DICT_NAME,
    get_job_progress,
    put_job_progress,
)
from pydantic import ValidationError

SUBMITTED = "2026-10-13T12:00:00+00:00"
STARTED = datetime(2026, 10, 13, 12, 0, 30, tzinfo=UTC)
STAGE_STARTED = datetime(2026, 10, 13, 12, 1, 0, tzinfo=UTC)
FINISHED = datetime(2026, 10, 13, 12, 4, 0, tzinfo=UTC)


def _record(**overrides) -> JobProgressRecord:
    values = {
        "stage": JobStage.REFORM,
        "execution": JobExecution.MONOLITHIC,
        "started_at": STARTED,
        "stage_started_at": STAGE_STARTED,
        "stage_durations": {JobStage.LOADING_DATA: 12.5, JobStage.BASELINE: 17.5},
    }
    return JobProgressRecord(**{**values, **overrides})


class TestJobProgressFieldsWithoutStageReporting:
    def test__legacy_job_adds_no_fields(self):
        assert (
            job_progress_fields(
                status="running",
                submitted_at=None,
                record=None,
                reports_stages=False,
            )
            == {}
        )

    def test__only_submission_time_is_reported(self):
        fields = job_progress_fields(
            status="running",
            submitted_at=SUBMITTED,
            record=_record(),
            reports_stages=False,
        )

        assert fields == {"submitted_at": "2026-10-13T12:00:00Z"}

    def test__malformed_submission_time_is_dropped(self):
        assert (
            job_progress_fields(
                status="running",
                submitted_at="not a time",
                record=None,
                reports_stages=False,
            )
            == {}
        )


class TestJobProgressFieldsWithStageReporting:
    def test__running_job_without_record_is_queued(self):
        fields = job_progress_fields(
            status="running",
            submitted_at=SUBMITTED,
            record=None,
            reports_stages=True,
        )

        assert fields == {
            "submitted_at": "2026-10-13T12:00:00Z",
            "stage": "queued",
            "progress": 0,
            # The path is unknown while queued, so the widest limit applies.
            "progress_max": 24,
        }

    def test__running_job_reports_stage_floor_and_timing(self):
        fields = job_progress_fields(
            status="running",
            submitted_at=SUBMITTED,
            record=_record(),
            reports_stages=True,
        )

        assert fields == {
            "submitted_at": "2026-10-13T12:00:00Z",
            "started_at": "2026-10-13T12:00:30Z",
            "stage": "reform",
            "stage_started_at": "2026-10-13T12:01:00Z",
            "progress": 67,
            "progress_max": 96,
            "stage_durations": {"loading_data": 12.5, "baseline": 17.5},
        }

    @pytest.mark.parametrize("completed", [0, 10, 19, 20])
    def test__completed_segments_are_reported_but_do_not_move_progress(self, completed):
        record = _record(
            stage=JobStage.SIMULATING,
            execution=JobExecution.SEGMENTED,
            segments=JobSegmentProgress(completed=completed, total=20),
        )

        fields = job_progress_fields(
            status="running",
            submitted_at=SUBMITTED,
            record=record,
            reports_stages=True,
        )

        assert fields["stage"] == "simulating"
        assert fields["progress"] == 5
        assert fields["progress_max"] == 96
        assert fields["segments"] == {"completed": completed, "total": 20}

    def test__running_job_before_its_execution_path_uses_the_lowest_floor(self):
        record = _record(stage=JobStage.LOADING_DATA, execution=None)

        fields = job_progress_fields(
            status="running",
            submitted_at=SUBMITTED,
            record=record,
            reports_stages=True,
        )

        assert fields["progress"] == 3
        assert fields["progress"] <= stage_progress_floor(
            JobExecution.MONOLITHIC, JobStage.LOADING_DATA
        )
        assert fields["progress_max"] == 54

    def test__running_progress_never_reaches_100(self):
        assert all(
            floor <= RUNNING_PROGRESS_CAP
            for floors in STAGE_PROGRESS_FLOOR.values()
            for floor in floors.values()
        )
        record = _record(stage=JobStage.OUTPUTS)

        fields = job_progress_fields(
            status="running",
            submitted_at=SUBMITTED,
            record=record,
            reports_stages=True,
        )

        assert fields["progress"] < 100
        assert fields["progress_max"] == RUNNING_PROGRESS_CAP

    def test__complete_job_reports_100_and_no_current_stage(self):
        record = _record(stage=JobStage.OUTPUTS, finished_at=FINISHED)

        fields = job_progress_fields(
            status="complete",
            submitted_at=SUBMITTED,
            record=record,
            reports_stages=True,
        )

        assert fields["progress"] == 100
        assert "progress_max" not in fields
        assert fields["finished_at"] == "2026-10-13T12:04:00Z"
        assert "stage" not in fields
        assert "stage_started_at" not in fields

    def test__complete_job_without_record_still_reports_100(self):
        fields = job_progress_fields(
            status="complete",
            submitted_at=SUBMITTED,
            record=None,
            reports_stages=True,
        )

        assert fields == {"submitted_at": "2026-10-13T12:00:00Z", "progress": 100}

    def test__failed_job_reports_the_stage_it_stopped_in(self):
        record = _record(finished_at=FINISHED)

        fields = job_progress_fields(
            status="failed",
            submitted_at=SUBMITTED,
            record=record,
            reports_stages=True,
        )

        assert fields["stage"] == "reform"
        assert fields["finished_at"] == "2026-10-13T12:04:00Z"
        assert "progress" not in fields
        assert "progress_max" not in fields

    def test__failed_job_without_record_reports_no_stage(self):
        fields = job_progress_fields(
            status="failed",
            submitted_at=SUBMITTED,
            record=None,
            reports_stages=True,
        )

        assert fields == {"submitted_at": "2026-10-13T12:00:00Z"}

    @pytest.mark.parametrize("status", ["running", "complete", "failed"])
    def test__fields_are_valid_public_status_fields(self, status):
        record = _record(
            stage=JobStage.SIMULATING,
            segments=JobSegmentProgress(completed=3, total=20),
            finished_at=FINISHED if status != "running" else None,
        )
        fields = job_progress_fields(
            status=status,
            submitted_at=SUBMITTED,
            record=record,
            reports_stages=True,
        )

        response = JobStatusResponse(status=status, **fields)

        assert response.model_dump(mode="json", exclude_none=True) == {
            "status": status,
            **fields,
        }


class TestJobProgressFieldsWithPredictedExecution:
    """The gateway predicts a job's run type at submission from its request."""

    @pytest.mark.parametrize(
        ("predicted_execution", "expected_progress_max"),
        [(JobExecution.SEGMENTED, 2), (JobExecution.MONOLITHIC, 24)],
    )
    def test__a_queued_job_uses_its_predicted_run_types_percents(
        self, predicted_execution, expected_progress_max
    ):
        fields = job_progress_fields(
            status="running",
            submitted_at=SUBMITTED,
            record=None,
            reports_stages=True,
            predicted_execution=predicted_execution,
        )

        assert fields["stage"] == "queued"
        assert fields["progress"] == 0
        assert fields["progress_max"] == expected_progress_max

    def test__a_started_job_before_the_worker_chooses_uses_the_prediction(self):
        record = _record(stage=JobStage.LOADING_DATA, execution=None)

        fields = job_progress_fields(
            status="running",
            submitted_at=SUBMITTED,
            record=record,
            reports_stages=True,
            predicted_execution=JobExecution.SEGMENTED,
        )

        assert fields["progress"] == 3
        assert fields["progress_max"] == 4

    def test__the_workers_run_type_wins_over_the_prediction(self):
        record = _record(stage=JobStage.LOADING_DATA, execution=JobExecution.MONOLITHIC)

        fields = job_progress_fields(
            status="running",
            submitted_at=SUBMITTED,
            record=record,
            reports_stages=True,
            predicted_execution=JobExecution.SEGMENTED,
        )

        assert fields["progress"] == 25
        assert fields["progress_max"] == 54


class TestMeasuredStageProgressFloors:
    """Each stage starts at the share of typical run time passed before it."""

    def test__floors_are_the_summed_shares_of_the_stage_medians(self):
        floors = measured_stage_progress_floors(
            JobExecution.MONOLITHIC,
            {
                JobStage.QUEUED: 10.0,
                JobStage.LOADING_DATA: 20.0,
                JobStage.BASELINE: 30.0,
                JobStage.REFORM: 30.0,
                JobStage.OUTPUTS: 10.0,
            },
        )

        assert floors == {
            JobStage.QUEUED: 0,
            JobStage.LOADING_DATA: 10,
            JobStage.BASELINE: 30,
            JobStage.REFORM: 60,
            JobStage.OUTPUTS: 90,
        }

    def test__a_segmented_run_uses_its_own_stages(self):
        floors = measured_stage_progress_floors(
            JobExecution.SEGMENTED,
            {
                JobStage.QUEUED: 6.0,
                JobStage.LOADING_DATA: 6.0,
                JobStage.SIMULATING: 102.0,
                JobStage.OUTPUTS: 6.0,
                # A stage outside the run type is ignored.
                JobStage.BASELINE: 600.0,
            },
        )

        assert floors == {
            JobStage.QUEUED: 0,
            JobStage.LOADING_DATA: 5,
            JobStage.SIMULATING: 10,
            JobStage.OUTPUTS: 95,
        }

    def test__shares_round_down_and_a_running_job_never_starts_a_stage_at_100(self):
        floors = measured_stage_progress_floors(
            JobExecution.SEGMENTED,
            {
                JobStage.QUEUED: 1.0,
                JobStage.LOADING_DATA: 1.0,
                JobStage.SIMULATING: 1.0,
                JobStage.OUTPUTS: 0.0,
            },
        )

        assert floors == {
            JobStage.QUEUED: 0,
            JobStage.LOADING_DATA: 33,
            JobStage.SIMULATING: 66,
            JobStage.OUTPUTS: RUNNING_PROGRESS_CAP,
        }

    def test__every_stage_gets_at_least_one_point(self):
        floors = measured_stage_progress_floors(
            JobExecution.MONOLITHIC,
            {
                JobStage.QUEUED: 0.0,
                JobStage.LOADING_DATA: 0.0,
                JobStage.BASELINE: 0.0,
                JobStage.REFORM: 100.0,
                JobStage.OUTPUTS: 0.0,
            },
        )

        assert floors == {
            JobStage.QUEUED: 0,
            JobStage.LOADING_DATA: 1,
            JobStage.BASELINE: 2,
            JobStage.REFORM: 3,
            JobStage.OUTPUTS: 99,
        }

    def test__a_long_first_stage_leaves_one_point_to_each_later_stage(self):
        floors = measured_stage_progress_floors(
            JobExecution.MONOLITHIC,
            {
                JobStage.QUEUED: 100.0,
                JobStage.LOADING_DATA: 0.0,
                JobStage.BASELINE: 0.0,
                JobStage.REFORM: 0.0,
                JobStage.OUTPUTS: 0.0,
            },
        )

        assert floors == {
            JobStage.QUEUED: 0,
            JobStage.LOADING_DATA: 96,
            JobStage.BASELINE: 97,
            JobStage.REFORM: 98,
            JobStage.OUTPUTS: 99,
        }

    def test__without_a_queue_median_the_queue_keeps_its_fixed_range(self):
        # Runs recorded before queue time was logged give no queue median.
        floors = measured_stage_progress_floors(
            JobExecution.MONOLITHIC,
            {
                JobStage.LOADING_DATA: 25.0,
                JobStage.BASELINE: 25.0,
                JobStage.REFORM: 25.0,
                JobStage.OUTPUTS: 25.0,
            },
        )

        fixed_loading_data_floor = STAGE_PROGRESS_FLOOR[JobExecution.MONOLITHIC][
            JobStage.LOADING_DATA
        ]
        assert floors == {
            JobStage.QUEUED: 0,
            JobStage.LOADING_DATA: fixed_loading_data_floor,
            JobStage.BASELINE: 43,
            JobStage.REFORM: 62,
            JobStage.OUTPUTS: 81,
        }

    @pytest.mark.parametrize(
        "stage_median_seconds",
        [
            # A worker stage of the run type has no median.
            {
                JobStage.QUEUED: 10.0,
                JobStage.LOADING_DATA: 20.0,
                JobStage.BASELINE: 30.0,
                JobStage.OUTPUTS: 10.0,
            },
            # No time passes in any stage.
            dict.fromkeys(STAGE_PROGRESS_FLOOR[JobExecution.MONOLITHIC], 0.0),
            # A median that is not a duration.
            {
                JobStage.QUEUED: 10.0,
                JobStage.LOADING_DATA: -20.0,
                JobStage.BASELINE: 30.0,
                JobStage.REFORM: 30.0,
                JobStage.OUTPUTS: 10.0,
            },
            {
                JobStage.QUEUED: 10.0,
                JobStage.LOADING_DATA: float("nan"),
                JobStage.BASELINE: 30.0,
                JobStage.REFORM: 30.0,
                JobStage.OUTPUTS: 10.0,
            },
        ],
    )
    def test__medians_that_cannot_place_every_stage_give_none(
        self, stage_median_seconds
    ):
        assert (
            measured_stage_progress_floors(
                JobExecution.MONOLITHIC, stage_median_seconds
            )
            is None
        )


class TestStageProgressFloor:
    @pytest.mark.parametrize(
        ("execution", "stages"),
        [
            (
                JobExecution.MONOLITHIC,
                [
                    JobStage.QUEUED,
                    JobStage.LOADING_DATA,
                    JobStage.BASELINE,
                    JobStage.REFORM,
                    JobStage.OUTPUTS,
                ],
            ),
            (
                JobExecution.SEGMENTED,
                [
                    JobStage.QUEUED,
                    JobStage.LOADING_DATA,
                    JobStage.SIMULATING,
                    JobStage.OUTPUTS,
                ],
            ),
        ],
    )
    def test__each_path_covers_its_stages_in_increasing_order(self, execution, stages):
        floors = STAGE_PROGRESS_FLOOR[execution]

        assert list(floors) == stages
        assert [floors[stage] for stage in stages] == sorted(floors.values())

    def test__a_stage_outside_the_path_uses_the_lowest_floor_of_any_path(self):
        assert stage_progress_floor(JobExecution.MONOLITHIC, JobStage.SIMULATING) == 5
        assert stage_progress_floor(None, JobStage.QUEUED) == 0


class TestStageProgressMax:
    @pytest.mark.parametrize(
        ("execution", "expected"),
        [
            (
                JobExecution.MONOLITHIC,
                {
                    JobStage.QUEUED: 24,
                    JobStage.LOADING_DATA: 54,
                    JobStage.BASELINE: 66,
                    JobStage.REFORM: 96,
                    JobStage.OUTPUTS: 99,
                },
            ),
            (
                JobExecution.SEGMENTED,
                {
                    JobStage.QUEUED: 2,
                    JobStage.LOADING_DATA: 4,
                    JobStage.SIMULATING: 96,
                    JobStage.OUTPUTS: 99,
                },
            ),
        ],
    )
    def test__limit_is_one_below_the_next_stage(self, execution, expected):
        assert {
            stage: stage_progress_max(execution, stage)
            for stage in STAGE_PROGRESS_FLOOR[execution]
        } == expected

    @pytest.mark.parametrize("execution", [None, *JobExecution])
    def test__limit_is_never_below_the_floor_or_above_the_cap(self, execution):
        for stage in JobStage:
            floor = stage_progress_floor(execution, stage)
            limit = stage_progress_max(execution, stage)
            assert floor <= limit <= RUNNING_PROGRESS_CAP

    def test__unknown_path_uses_the_highest_limit_of_any_path(self):
        assert stage_progress_max(None, JobStage.QUEUED) == 24
        assert stage_progress_max(None, JobStage.LOADING_DATA) == 54


class TestSupportedJobProgressCapability:
    def test__current_version_is_supported(self):
        assert (
            supported_job_progress_capability(JOB_PROGRESS_CAPABILITY_VERSION)
            == JOB_PROGRESS_CAPABILITY_VERSION
        )

    @pytest.mark.parametrize("value", [None, True, "1", 0, 2, 1.0])
    def test__other_values_are_unsupported(self, value):
        assert supported_job_progress_capability(value) is None


class TestJobQueueSeconds:
    def test__seconds_from_the_submission_to_the_first_start(self):
        assert job_queue_seconds(SUBMITTED, started_at=STARTED) == 30.0

    def test__seconds_are_rounded_to_hundredths(self):
        started_at = datetime(2026, 10, 13, 12, 0, 7, 254_000, tzinfo=UTC)

        assert job_queue_seconds(SUBMITTED, started_at=started_at) == 7.25

    def test__a_start_before_the_submission_counts_as_no_wait(self):
        # Only the gateway's and the worker's clocks differing can cause it.
        started_at = datetime(2026, 10, 13, 11, 59, 59, 800_000, tzinfo=UTC)

        assert job_queue_seconds(SUBMITTED, started_at=started_at) == 0.0

    @pytest.mark.parametrize(
        "submitted_at",
        [None, "not a time", "2026-10-13T12:00:00", {"at": SUBMITTED}],
    )
    def test__a_missing_or_unreadable_submission_time_gives_none(self, submitted_at):
        assert job_queue_seconds(submitted_at, started_at=STARTED) is None

    @pytest.mark.parametrize(
        "submitted_at", [0, 1760356800, "1760356800", 1760356800.0]
    )
    def test__a_number_is_not_read_as_a_unix_time(self, submitted_at):
        # The gateway sends an ISO 8601 time; a number means another sender.
        assert job_queue_seconds(submitted_at, started_at=STARTED) is None


class TestJobProgressModels:
    def test__completed_segments_cannot_exceed_total(self):
        with pytest.raises(ValidationError):
            JobSegmentProgress(completed=21, total=20)

    def test__record_without_attempts_counts_one_attempt(self):
        payload = _record().model_dump(mode="json")
        payload.pop("attempts")

        assert JobProgressRecord.model_validate(payload).attempts == 1

    def test__record_requires_timezone_aware_times(self):
        with pytest.raises(ValidationError):
            _record(started_at=datetime(2026, 10, 13, 12, 0, 30))


class TestJobProgressState:
    def test__record_round_trips_through_the_store(self, mock_modal):
        record = _record(segments=JobSegmentProgress(completed=2, total=20))

        put_job_progress("fc-job-123", record)

        assert get_job_progress("fc-job-123") == record
        stored = mock_modal["dicts"][JOB_PROGRESS_DICT_NAME]["fc-job-123"]
        assert stored["stage"] == "reform"

    @pytest.mark.usefixtures("mock_modal")
    def test__missing_record_is_none(self):
        assert get_job_progress("fc-unknown") is None
