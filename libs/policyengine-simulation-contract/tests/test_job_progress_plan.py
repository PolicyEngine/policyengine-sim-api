"""Tests for a job's progress plan, chosen at submission and read on every poll."""

from datetime import UTC, datetime, timedelta

import pytest
from policyengine_simulation_contract.gateway_models import JobStatusResponse
from policyengine_simulation_contract.job_progress import (
    RUNNING_PROGRESS_CAP,
    STAGE_PROGRESS_FLOOR,
    JobExecution,
    JobProgressRecord,
    JobStage,
)
from policyengine_simulation_contract.job_progress_plan import (
    JobProgressPlan,
    PlannedStage,
    choose_progress_plan,
    default_progress_plan,
    measured_progress_plan,
    running_job_fields,
)
from policyengine_simulation_contract.runtime_estimates import (
    DurationEstimate,
    RuntimeEstimate,
    RuntimeEstimateTable,
)
from pydantic import ValidationError

SUBMITTED = "2026-11-28T12:00:00+00:00"
ANSWERED_AT = datetime(2026, 11, 28, 12, 3, 0, tzinfo=UTC)
SAMPLE_COUNT = 400
US_NATIONAL_REQUEST = {"country": "us", "scope": "macro", "region": "us"}


def _duration(median_seconds: float, p90_seconds: float | None = None):
    return DurationEstimate(
        median_seconds=median_seconds,
        p90_seconds=median_seconds if p90_seconds is None else p90_seconds,
        sample_count=SAMPLE_COUNT,
    )


def _estimate(
    *,
    stage_medians: dict[JobStage, float],
    run_type: JobExecution = JobExecution.SEGMENTED,
    country: str = "us",
    region_type: str | None = "national",
    total: DurationEstimate | None = None,
) -> RuntimeEstimate:
    return RuntimeEstimate(
        country=country,
        region_type=region_type,
        run_type=run_type,
        includes_queue_time=JobStage.QUEUED in stage_medians,
        total=total or _duration(600.0, 900.0),
        stages={stage: _duration(seconds) for stage, seconds in stage_medians.items()},
    )


US_NATIONAL_SEGMENTED = _estimate(
    stage_medians={
        JobStage.QUEUED: 30.0,
        JobStage.LOADING_DATA: 30.0,
        JobStage.SIMULATING: 510.0,
        JobStage.OUTPUTS: 30.0,
    }
)


def _table(*estimates: RuntimeEstimate) -> RuntimeEstimateTable:
    computed_at = datetime(2026, 11, 28, 4, 20, tzinfo=UTC)
    return RuntimeEstimateTable(
        computed_at=computed_at,
        window_start=computed_at - timedelta(days=30),
        window_end=computed_at,
        estimates=estimates,
    )


def _start_percents(plan: JobProgressPlan) -> dict[JobStage, int]:
    return {planned.stage: planned.start_percent for planned in plan.stages}


def _record(**overrides) -> JobProgressRecord:
    values = {
        "stage": JobStage.SIMULATING,
        "execution": JobExecution.SEGMENTED,
        "started_at": "2026-11-28T12:00:30Z",
        "stage_started_at": "2026-11-28T12:01:00Z",
    }
    return JobProgressRecord.model_validate({**values, **overrides})


class TestDefaultProgressPlan:
    @pytest.mark.parametrize("execution", list(JobExecution))
    def test__stages_start_at_the_fixed_percents_with_no_durations(self, execution):
        plan = default_progress_plan(execution)

        assert plan.execution is execution
        assert _start_percents(plan) == dict(STAGE_PROGRESS_FLOOR[execution])
        assert all(planned.expected_seconds is None for planned in plan.stages)
        assert plan.expected_duration_seconds is None
        assert plan.expected_duration_p90_seconds is None
        assert plan.sample_count is None


class TestMeasuredProgressPlan:
    """Each stage starts at the share of typical run time passed before it."""

    def test__stages_start_at_the_summed_shares_of_their_medians(self):
        plan = measured_progress_plan(
            _estimate(
                run_type=JobExecution.MONOLITHIC,
                stage_medians={
                    JobStage.QUEUED: 10.0,
                    JobStage.LOADING_DATA: 20.0,
                    JobStage.BASELINE: 30.0,
                    JobStage.REFORM: 30.0,
                    JobStage.OUTPUTS: 10.0,
                },
            )
        )

        assert plan is not None
        assert plan.execution is JobExecution.MONOLITHIC
        assert _start_percents(plan) == {
            JobStage.QUEUED: 0,
            JobStage.LOADING_DATA: 10,
            JobStage.BASELINE: 30,
            JobStage.REFORM: 60,
            JobStage.OUTPUTS: 90,
        }

    def test__the_plan_carries_the_measured_durations(self):
        plan = measured_progress_plan(US_NATIONAL_SEGMENTED)

        assert plan is not None
        assert {planned.stage: planned.expected_seconds for planned in plan.stages} == {
            JobStage.QUEUED: 30.0,
            JobStage.LOADING_DATA: 30.0,
            JobStage.SIMULATING: 510.0,
            JobStage.OUTPUTS: 30.0,
        }
        assert plan.expected_duration_seconds == 600.0
        assert plan.expected_duration_p90_seconds == 900.0
        assert plan.sample_count == SAMPLE_COUNT

    def test__a_stage_outside_the_run_type_is_ignored(self):
        estimate = _estimate(
            stage_medians={
                JobStage.QUEUED: 6.0,
                JobStage.LOADING_DATA: 6.0,
                JobStage.SIMULATING: 102.0,
                JobStage.OUTPUTS: 6.0,
                JobStage.BASELINE: 600.0,
            }
        )

        plan = measured_progress_plan(estimate)

        assert plan is not None
        assert _start_percents(plan) == {
            JobStage.QUEUED: 0,
            JobStage.LOADING_DATA: 5,
            JobStage.SIMULATING: 10,
            JobStage.OUTPUTS: 95,
        }

    def test__shares_round_down_and_no_stage_starts_at_100(self):
        plan = measured_progress_plan(
            _estimate(
                stage_medians={
                    JobStage.QUEUED: 1.0,
                    JobStage.LOADING_DATA: 1.0,
                    JobStage.SIMULATING: 1.0,
                    JobStage.OUTPUTS: 0.0,
                }
            )
        )

        assert plan is not None
        assert _start_percents(plan) == {
            JobStage.QUEUED: 0,
            JobStage.LOADING_DATA: 33,
            JobStage.SIMULATING: 66,
            JobStage.OUTPUTS: RUNNING_PROGRESS_CAP,
        }

    def test__every_stage_gets_at_least_one_point(self):
        plan = measured_progress_plan(
            _estimate(
                run_type=JobExecution.MONOLITHIC,
                stage_medians={
                    JobStage.QUEUED: 0.0,
                    JobStage.LOADING_DATA: 0.0,
                    JobStage.BASELINE: 0.0,
                    JobStage.REFORM: 100.0,
                    JobStage.OUTPUTS: 0.0,
                },
            )
        )

        assert plan is not None
        assert _start_percents(plan) == {
            JobStage.QUEUED: 0,
            JobStage.LOADING_DATA: 1,
            JobStage.BASELINE: 2,
            JobStage.REFORM: 3,
            JobStage.OUTPUTS: 99,
        }

    def test__a_long_first_stage_leaves_one_point_to_each_later_stage(self):
        plan = measured_progress_plan(
            _estimate(
                run_type=JobExecution.MONOLITHIC,
                stage_medians={
                    JobStage.QUEUED: 100.0,
                    JobStage.LOADING_DATA: 0.0,
                    JobStage.BASELINE: 0.0,
                    JobStage.REFORM: 0.0,
                    JobStage.OUTPUTS: 0.0,
                },
            )
        )

        assert plan is not None
        assert _start_percents(plan) == {
            JobStage.QUEUED: 0,
            JobStage.LOADING_DATA: 96,
            JobStage.BASELINE: 97,
            JobStage.REFORM: 98,
            JobStage.OUTPUTS: 99,
        }

    @pytest.mark.parametrize(
        "estimate",
        [
            pytest.param(
                _estimate(
                    stage_medians={
                        JobStage.LOADING_DATA: 30.0,
                        JobStage.SIMULATING: 510.0,
                        JobStage.OUTPUTS: 30.0,
                    }
                ),
                id="no queue median: runs recorded before queue time was logged",
            ),
            pytest.param(
                _estimate(
                    run_type=JobExecution.MONOLITHIC,
                    stage_medians={
                        JobStage.QUEUED: 10.0,
                        JobStage.LOADING_DATA: 55.0,
                        JobStage.BASELINE: 91.0,
                        JobStage.OUTPUTS: 1.0,
                    },
                ),
                id="no reform median",
            ),
            pytest.param(
                _estimate(
                    stage_medians={
                        JobStage.QUEUED: 0.0,
                        JobStage.LOADING_DATA: 0.0,
                        JobStage.SIMULATING: 0.0,
                        JobStage.OUTPUTS: 0.0,
                    }
                ),
                id="no time passes",
            ),
            pytest.param(
                _estimate(
                    stage_medians={
                        JobStage.QUEUED: 30.0,
                        JobStage.LOADING_DATA: 30.0,
                        JobStage.SIMULATING: float("inf"),
                        JobStage.OUTPUTS: 30.0,
                    }
                ),
                id="an infinite stage median",
            ),
            pytest.param(
                US_NATIONAL_SEGMENTED.model_copy(
                    update={
                        "total": DurationEstimate(
                            median_seconds=600.0,
                            p90_seconds=float("inf"),
                            sample_count=SAMPLE_COUNT,
                        )
                    }
                ),
                id="an infinite total",
            ),
        ],
    )
    def test__an_incomplete_estimate_gives_no_plan(self, estimate):
        assert measured_progress_plan(estimate) is None

    def test__huge_medians_still_give_rising_starts(self):
        plan = measured_progress_plan(
            _estimate(
                stage_medians={
                    JobStage.QUEUED: 1e307,
                    JobStage.LOADING_DATA: 1e307,
                    JobStage.SIMULATING: 1e307,
                    JobStage.OUTPUTS: 1e307,
                }
            )
        )

        assert plan is not None
        assert _start_percents(plan) == {
            JobStage.QUEUED: 0,
            JobStage.LOADING_DATA: 25,
            JobStage.SIMULATING: 50,
            JobStage.OUTPUTS: 75,
        }

    def test__medians_whose_sum_is_not_finite_give_no_plan(self):
        estimate = _estimate(
            stage_medians={
                JobStage.QUEUED: 1e308,
                JobStage.LOADING_DATA: 1e308,
                JobStage.SIMULATING: 1e308,
                JobStage.OUTPUTS: 1e308,
            }
        )

        assert measured_progress_plan(estimate) is None


class TestChooseProgressPlan:
    def test__a_kind_with_a_complete_estimate_gets_its_measured_plan(self):
        plan = choose_progress_plan(
            US_NATIONAL_REQUEST, table=_table(US_NATIONAL_SEGMENTED)
        )

        assert plan == measured_progress_plan(US_NATIONAL_SEGMENTED)

    @pytest.mark.parametrize(
        ("request_fields", "expected_execution"),
        [
            (US_NATIONAL_REQUEST, JobExecution.SEGMENTED),
            ({**US_NATIONAL_REQUEST, "include_cliffs": True}, JobExecution.MONOLITHIC),
            (
                {"country": "us", "scope": "macro", "region": "state/ut"},
                JobExecution.MONOLITHIC,
            ),
            ({"country": "us", "scope": "household"}, JobExecution.MONOLITHIC),
        ],
    )
    def test__without_a_table_the_run_types_default_plan_applies(
        self, request_fields, expected_execution
    ):
        plan = choose_progress_plan(request_fields, table=None)

        assert plan == default_progress_plan(expected_execution)

    def test__only_the_kinds_own_estimate_counts(self):
        # A country-wide estimate is no substitute for a missing region type.
        country_wide = US_NATIONAL_SEGMENTED.model_copy(update={"region_type": None})
        state = _estimate(
            run_type=JobExecution.MONOLITHIC,
            region_type="state",
            stage_medians={
                JobStage.QUEUED: 10.0,
                JobStage.LOADING_DATA: 20.0,
                JobStage.BASELINE: 30.0,
                JobStage.REFORM: 30.0,
                JobStage.OUTPUTS: 10.0,
            },
        )

        plan = choose_progress_plan(
            US_NATIONAL_REQUEST, table=_table(country_wide, state)
        )

        assert plan == default_progress_plan(JobExecution.SEGMENTED)

    def test__a_region_of_no_known_type_gets_the_default_plan(self):
        country_wide = _estimate(
            run_type=JobExecution.MONOLITHIC,
            region_type=None,
            stage_medians={
                JobStage.QUEUED: 10.0,
                JobStage.LOADING_DATA: 20.0,
                JobStage.BASELINE: 30.0,
                JobStage.REFORM: 30.0,
                JobStage.OUTPUTS: 10.0,
            },
        )

        plan = choose_progress_plan(
            {"country": "us", "scope": "macro", "region": "Utah"},
            table=_table(country_wide),
        )

        assert plan == default_progress_plan(JobExecution.MONOLITHIC)

    def test__an_incomplete_estimate_gets_the_default_plan(self):
        without_queue = _estimate(
            stage_medians={
                JobStage.LOADING_DATA: 30.0,
                JobStage.SIMULATING: 510.0,
                JobStage.OUTPUTS: 30.0,
            }
        )

        plan = choose_progress_plan(US_NATIONAL_REQUEST, table=_table(without_queue))

        assert plan == default_progress_plan(JobExecution.SEGMENTED)


class TestJobProgressPlanModel:
    def test__a_plan_round_trips_through_json(self):
        plan = measured_progress_plan(US_NATIONAL_SEGMENTED)

        assert plan is not None
        assert JobProgressPlan.model_validate(plan.model_dump(mode="json")) == plan

    @pytest.mark.parametrize(
        "starts",
        [[0, 10, 10, 95], [0, 50, 10, 95], [5, 10, 20, 95], [0, 10, 20, 100]],
    )
    def test__stage_starts_must_rise_from_0_and_stay_below_100(self, starts):
        stages = [
            PlannedStage(stage=stage, start_percent=start)
            if start <= RUNNING_PROGRESS_CAP
            else {"stage": stage, "start_percent": start}
            for stage, start in zip(
                STAGE_PROGRESS_FLOOR[JobExecution.SEGMENTED], starts, strict=True
            )
        ]

        with pytest.raises(ValidationError):
            JobProgressPlan(execution=JobExecution.SEGMENTED, stages=stages)

    def test__a_plans_stages_must_be_its_run_types(self):
        stages = [
            {"stage": stage, "start_percent": start}
            for stage, start in STAGE_PROGRESS_FLOOR[JobExecution.SEGMENTED].items()
        ]

        with pytest.raises(ValidationError):
            JobProgressPlan(execution=JobExecution.MONOLITHIC, stages=stages)

    def test__a_duration_that_is_not_finite_is_refused(self):
        with pytest.raises(ValidationError):
            PlannedStage(
                stage=JobStage.QUEUED, start_percent=0, expected_seconds=float("inf")
            )


class TestRunningJobFields:
    def test__a_queued_job_with_a_measured_plan(self):
        fields = running_job_fields(
            plan=measured_progress_plan(US_NATIONAL_SEGMENTED),
            record=None,
            submitted_at=SUBMITTED,
            answered_at=ANSWERED_AT,
        )

        assert fields == {
            # 30 of 600 seconds pass in the queue: loading data starts at 5%.
            "progress": 0,
            "progress_max": 4,
            "stage_expected_seconds": 30.0,
            "expected_duration_seconds": 600.0,
            "expected_duration_p90_seconds": 900.0,
            "estimate_sample_count": SAMPLE_COUNT,
            "elapsed_seconds": 180.0,
            # A queued job's stage started when it was submitted.
            "stage_elapsed_seconds": 180.0,
        }

    def test__a_running_stage_with_a_measured_plan(self):
        fields = running_job_fields(
            plan=measured_progress_plan(US_NATIONAL_SEGMENTED),
            record=_record(),
            submitted_at=SUBMITTED,
            answered_at=ANSWERED_AT,
        )

        # 60 of 600 seconds pass before simulating, 570 before outputs.
        assert fields["progress"] == 10
        assert fields["progress_max"] == 94
        assert fields["stage_expected_seconds"] == 510.0
        assert fields["elapsed_seconds"] == 180.0
        assert fields["stage_elapsed_seconds"] == 120.0

    def test__the_last_stage_stops_below_100(self):
        fields = running_job_fields(
            plan=measured_progress_plan(US_NATIONAL_SEGMENTED),
            record=_record(stage=JobStage.OUTPUTS),
            submitted_at=SUBMITTED,
            answered_at=ANSWERED_AT,
        )

        assert fields["progress"] == 95
        assert fields["progress_max"] == RUNNING_PROGRESS_CAP

    @pytest.mark.parametrize(
        ("execution", "stage", "expected_range"),
        [
            (JobExecution.MONOLITHIC, JobStage.QUEUED, (0, 24)),
            (JobExecution.MONOLITHIC, JobStage.LOADING_DATA, (25, 54)),
            (JobExecution.MONOLITHIC, JobStage.BASELINE, (55, 66)),
            (JobExecution.MONOLITHIC, JobStage.REFORM, (67, 96)),
            (JobExecution.MONOLITHIC, JobStage.OUTPUTS, (97, 99)),
            (JobExecution.SEGMENTED, JobStage.QUEUED, (0, 2)),
            (JobExecution.SEGMENTED, JobStage.LOADING_DATA, (3, 4)),
            (JobExecution.SEGMENTED, JobStage.SIMULATING, (5, 96)),
            (JobExecution.SEGMENTED, JobStage.OUTPUTS, (97, 99)),
        ],
    )
    def test__the_default_plan_gives_the_fixed_percents_and_no_durations(
        self, execution, stage, expected_range
    ):
        record = (
            None
            if stage is JobStage.QUEUED
            else _record(stage=stage, execution=execution)
        )

        fields = running_job_fields(
            plan=default_progress_plan(execution),
            record=record,
            submitted_at=SUBMITTED,
            answered_at=ANSWERED_AT,
        )

        assert (fields["progress"], fields["progress_max"]) == expected_range
        assert set(fields) == {
            "progress",
            "progress_max",
            "elapsed_seconds",
            "stage_elapsed_seconds",
        }

    def test__the_plan_applies_before_the_worker_records_its_run_type(self):
        fields = running_job_fields(
            plan=default_progress_plan(JobExecution.SEGMENTED),
            record=_record(stage=JobStage.LOADING_DATA, execution=None),
            submitted_at=SUBMITTED,
            answered_at=ANSWERED_AT,
        )

        assert (fields["progress"], fields["progress_max"]) == (3, 4)

    @pytest.mark.parametrize(
        "record",
        [
            pytest.param(
                _record(stage=JobStage.BASELINE, execution=JobExecution.MONOLITHIC),
                id="the worker ran the other run type",
            ),
            pytest.param(None, id="no plan"),
        ],
    )
    def test__without_a_plan_for_the_run_only_elapsed_times_are_reported(self, record):
        plan = None if record is None else measured_progress_plan(US_NATIONAL_SEGMENTED)

        fields = running_job_fields(
            plan=plan, record=record, submitted_at=SUBMITTED, answered_at=ANSWERED_AT
        )

        assert set(fields) == {"elapsed_seconds", "stage_elapsed_seconds"}

    def test__segments_completed_do_not_move_progress(self):
        fields = running_job_fields(
            plan=default_progress_plan(JobExecution.SEGMENTED),
            record=_record(segments={"completed": 19, "total": 20}),
            submitted_at=SUBMITTED,
            answered_at=ANSWERED_AT,
        )

        assert (fields["progress"], fields["progress_max"]) == (5, 96)

    def test__elapsed_times_are_rounded_to_hundredths(self):
        fields = running_job_fields(
            plan=None,
            record=_record(),
            submitted_at=SUBMITTED,
            answered_at=datetime(2026, 11, 28, 12, 3, 0, 123456, tzinfo=UTC),
        )

        assert fields["elapsed_seconds"] == 180.12
        assert fields["stage_elapsed_seconds"] == 120.12

    def test__a_stage_start_after_the_answer_counts_as_no_time(self):
        # The worker's clock and the gateway's can differ.
        fields = running_job_fields(
            plan=None,
            record=_record(stage_started_at="2026-11-28T12:03:02Z"),
            submitted_at=SUBMITTED,
            answered_at=ANSWERED_AT,
        )

        assert fields["stage_elapsed_seconds"] == 0.0

    def test__an_unreadable_submission_time_gives_no_elapsed_time(self):
        fields = running_job_fields(
            plan=default_progress_plan(JobExecution.SEGMENTED),
            record=None,
            submitted_at="not a time",
            answered_at=ANSWERED_AT,
        )

        assert "elapsed_seconds" not in fields
        assert "stage_elapsed_seconds" not in fields
        assert fields["progress_max"] == 2

    @pytest.mark.parametrize(
        "record",
        [None, _record(), _record(stage=JobStage.OUTPUTS)],
    )
    def test__fields_are_valid_public_status_fields(self, record):
        fields = running_job_fields(
            plan=measured_progress_plan(US_NATIONAL_SEGMENTED),
            record=record,
            submitted_at=SUBMITTED,
            answered_at=ANSWERED_AT,
        )

        status = JobStatusResponse.model_validate({"status": "running", **fields})

        assert status.model_dump(mode="json", exclude_none=True) == {
            "status": "running",
            **fields,
        }
