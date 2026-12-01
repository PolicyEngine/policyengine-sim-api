"""Runtime estimates on a running job's status (``GET /jobs/{job_id}``).

At submission the gateway chooses the job's progress plan: its kind's
measured plan from the runtime estimates table, else its run type's default
plan. Every poll of the job reads only that stored plan.
"""

import logging
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from policyengine_simulation_contract.job_progress import (
    JOB_PROGRESS_CAPABILITY_VERSION,
    JobExecution,
    JobProgressRecord,
    JobStage,
)
from policyengine_simulation_contract.job_progress_state import (
    JOB_PROGRESS_DICT_NAME,
)
from policyengine_simulation_contract.runtime_estimates import (
    RUNTIME_ESTIMATE_TABLE_KEY,
    RUNTIME_ESTIMATES_DICT_NAME,
    DurationEstimate,
    RuntimeEstimate,
    RuntimeEstimateTable,
)
from policyengine_simulation_gateway import job_status_routes, runtime_estimates_copy

JOB_METADATA_DICT_NAME = "simulation-api-job-metadata"
SUBMITTED_AT = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)
ANSWERED_AT = SUBMITTED_AT + timedelta(minutes=3)
PLAN_DURATION_FIELDS = {
    "expected_duration_seconds",
    "expected_duration_p90_seconds",
    "stage_expected_seconds",
    "estimate_sample_count",
}
ELAPSED_FIELDS = {"elapsed_seconds", "stage_elapsed_seconds"}
US_NATIONAL_REQUEST = {"country": "us", "scope": "macro", "reform": {}}


def _duration(median_seconds: float, p90_seconds: float | None = None):
    return DurationEstimate(
        median_seconds=median_seconds,
        p90_seconds=median_seconds if p90_seconds is None else p90_seconds,
        sample_count=400,
    )


def _segmented_estimate(simulating_seconds: float = 510.0) -> RuntimeEstimate:
    return RuntimeEstimate(
        country="us",
        region_type="national",
        run_type=JobExecution.SEGMENTED,
        includes_queue_time=True,
        total=_duration(600.0, 900.0),
        stages={
            JobStage.QUEUED: _duration(30.0),
            JobStage.LOADING_DATA: _duration(30.0),
            JobStage.SIMULATING: _duration(simulating_seconds),
            JobStage.OUTPUTS: _duration(30.0),
        },
    )


US_NATIONAL_SEGMENTED = _segmented_estimate()


def _store_table(mock_modal, *estimates, computed_at=None) -> None:
    computed_at = computed_at or datetime.now(UTC) - timedelta(hours=1)
    table = RuntimeEstimateTable(
        computed_at=computed_at,
        window_start=computed_at - timedelta(days=30),
        window_end=computed_at,
        estimates=estimates,
    )
    mock_modal["dicts"].setdefault(RUNTIME_ESTIMATES_DICT_NAME, {})[
        RUNTIME_ESTIMATE_TABLE_KEY
    ] = table.model_dump(mode="json")


@pytest.fixture
def stage_reporting_worker(mock_modal, monkeypatch):
    """Declare stage reporting on the latest bundle, and fix the answer time."""
    bundles = mock_modal["dicts"]["simulation-api-routing-state"]["active"]["bundles"]
    bundles["4.10.0"] = {
        **bundles["4.10.0"],
        "job_progress": JOB_PROGRESS_CAPABILITY_VERSION,
    }
    monkeypatch.setattr(job_status_routes, "current_utc_time", lambda: ANSWERED_AT)
    return mock_modal


def _submit_running(mock_modal, client: TestClient, request=None) -> str:
    response = client.post(
        "/simulate/economy/comparison", json=request or US_NATIONAL_REQUEST
    )
    assert response.status_code == 200
    job_id = response.json()["job_id"]
    metadata = mock_modal["dicts"][JOB_METADATA_DICT_NAME][job_id]
    metadata["submitted_at"] = SUBMITTED_AT.isoformat()
    mock_modal["func"].last_call.running = True
    return job_id


def _store_record(mock_modal, job_id: str, **overrides) -> None:
    values = {
        "stage": JobStage.SIMULATING,
        "execution": JobExecution.SEGMENTED,
        "started_at": "2026-11-28T12:00:30Z",
        "stage_started_at": "2026-11-28T12:01:00Z",
    }
    record = JobProgressRecord.model_validate({**values, **overrides})
    mock_modal["dicts"].setdefault(JOB_PROGRESS_DICT_NAME, {})[job_id] = (
        record.model_dump(mode="json")
    )


def _start_another_container(monkeypatch) -> None:
    """Give the next poll a gateway container that has read no table."""
    monkeypatch.setattr(
        runtime_estimates_copy,
        "RUNTIME_ESTIMATE_TABLE",
        runtime_estimates_copy.RuntimeEstimateTableCopy(),
    )


class TestJobWithAMeasuredPlan:
    def test__a_queued_job_reports_its_kinds_typical_durations(
        self, stage_reporting_worker, client: TestClient
    ):
        _store_table(stage_reporting_worker, US_NATIONAL_SEGMENTED)
        job_id = _submit_running(stage_reporting_worker, client)

        response = client.get(f"/jobs/{job_id}")

        assert response.status_code == 202
        body = response.json()
        assert body["stage"] == "queued"
        assert {key: body[key] for key in PLAN_DURATION_FIELDS | ELAPSED_FIELDS} == {
            "expected_duration_seconds": 600.0,
            "expected_duration_p90_seconds": 900.0,
            "stage_expected_seconds": 30.0,
            "estimate_sample_count": 400,
            "elapsed_seconds": 180.0,
            "stage_elapsed_seconds": 180.0,
        }
        assert body["progress"] == 0
        assert body["progress_max"] == 4
        assert "progress_plan" not in body

    def test__a_running_stage_starts_at_its_measured_share(
        self, stage_reporting_worker, client: TestClient
    ):
        _store_table(stage_reporting_worker, US_NATIONAL_SEGMENTED)
        job_id = _submit_running(stage_reporting_worker, client)
        _store_record(stage_reporting_worker, job_id)

        body = client.get(f"/jobs/{job_id}").json()

        assert body["stage"] == "simulating"
        assert body["progress"] == 10
        assert body["progress_max"] == 94
        assert body["stage_expected_seconds"] == 510.0
        assert body["stage_elapsed_seconds"] == 120.0

    def test__a_table_update_after_submission_never_changes_the_job(
        self, stage_reporting_worker, client: TestClient, monkeypatch
    ):
        _store_table(stage_reporting_worker, US_NATIONAL_SEGMENTED)
        job_id = _submit_running(stage_reporting_worker, client)
        _store_record(stage_reporting_worker, job_id)
        before = client.get(f"/jobs/{job_id}").json()

        _store_table(
            stage_reporting_worker, _segmented_estimate(simulating_seconds=60.0)
        )
        _start_another_container(monkeypatch)
        after = client.get(f"/jobs/{job_id}").json()

        assert (after["progress"], after["progress_max"]) == (10, 94)
        assert after == before

    def test__every_container_answers_from_the_stored_plan(
        self, stage_reporting_worker, client: TestClient, monkeypatch
    ):
        _store_table(stage_reporting_worker, US_NATIONAL_SEGMENTED)
        job_id = _submit_running(stage_reporting_worker, client)
        _store_record(stage_reporting_worker, job_id)
        before = client.get(f"/jobs/{job_id}").json()

        # Polls never read the table, so one that can't be read changes nothing.
        stage_reporting_worker["dicts"][RUNTIME_ESTIMATES_DICT_NAME] = {
            RUNTIME_ESTIMATE_TABLE_KEY: {"schema_version": 99}
        }
        _start_another_container(monkeypatch)

        assert client.get(f"/jobs/{job_id}").json() == before

    def test__a_worker_running_the_other_run_type_reports_no_percents(
        self, stage_reporting_worker, client: TestClient
    ):
        _store_table(stage_reporting_worker, US_NATIONAL_SEGMENTED)
        job_id = _submit_running(stage_reporting_worker, client)
        _store_record(
            stage_reporting_worker,
            job_id,
            stage=JobStage.BASELINE,
            execution=JobExecution.MONOLITHIC,
        )

        body = client.get(f"/jobs/{job_id}").json()

        assert body["stage"] == "baseline"
        assert "progress" not in body
        assert not PLAN_DURATION_FIELDS & set(body)
        assert set(body) >= ELAPSED_FIELDS

    @pytest.mark.parametrize("outcome", ["complete", "failed"])
    def test__a_finished_job_reports_no_plan_or_elapsed_fields(
        self, stage_reporting_worker, client: TestClient, outcome
    ):
        _store_table(stage_reporting_worker, US_NATIONAL_SEGMENTED)
        job_id = _submit_running(stage_reporting_worker, client)
        call = stage_reporting_worker["func"].last_call
        call.running = False
        if outcome == "failed":
            call.error = RuntimeError("worker crashed")
        _store_record(
            stage_reporting_worker,
            job_id,
            stage=JobStage.OUTPUTS,
            finished_at="2026-11-28T12:02:00Z",
        )

        body = client.get(f"/jobs/{job_id}").json()

        assert body["status"] == outcome
        assert not (PLAN_DURATION_FIELDS | ELAPSED_FIELDS) & set(body)


class TestJobWithTheDefaultPlan:
    def _assert_default_plan(self, body, expected_progress_max):
        assert body["progress"] == 0
        assert body["progress_max"] == expected_progress_max
        assert not PLAN_DURATION_FIELDS & set(body)
        assert body["elapsed_seconds"] == 180.0

    def test__a_kind_without_an_estimate(
        self, stage_reporting_worker, client: TestClient
    ):
        _store_table(stage_reporting_worker, US_NATIONAL_SEGMENTED)
        job_id = _submit_running(
            stage_reporting_worker, client, {"country": "uk", "scope": "macro"}
        )

        self._assert_default_plan(client.get(f"/jobs/{job_id}").json(), 24)

    def test__no_stored_table(self, stage_reporting_worker, client: TestClient):
        job_id = _submit_running(stage_reporting_worker, client)

        self._assert_default_plan(client.get(f"/jobs/{job_id}").json(), 2)

    def test__a_table_older_than_three_days(
        self, stage_reporting_worker, client: TestClient
    ):
        _store_table(
            stage_reporting_worker,
            US_NATIONAL_SEGMENTED,
            computed_at=datetime.now(UTC) - timedelta(days=3, hours=1),
        )
        job_id = _submit_running(stage_reporting_worker, client)

        self._assert_default_plan(client.get(f"/jobs/{job_id}").json(), 2)

    def test__an_estimate_without_a_queue_stage(
        self, stage_reporting_worker, client: TestClient
    ):
        without_queue = US_NATIONAL_SEGMENTED.model_copy(
            update={
                "includes_queue_time": False,
                "stages": {
                    stage: duration
                    for stage, duration in US_NATIONAL_SEGMENTED.stages.items()
                    if stage is not JobStage.QUEUED
                },
            }
        )
        _store_table(stage_reporting_worker, without_queue)
        job_id = _submit_running(stage_reporting_worker, client)

        self._assert_default_plan(client.get(f"/jobs/{job_id}").json(), 2)

    def test__an_infinite_duration_in_the_table(
        self, stage_reporting_worker, client: TestClient
    ):
        infinite_total = DurationEstimate(
            median_seconds=600.0, p90_seconds=float("inf"), sample_count=400
        )
        _store_table(
            stage_reporting_worker,
            US_NATIONAL_SEGMENTED.model_copy(update={"total": infinite_total}),
        )
        job_id = _submit_running(stage_reporting_worker, client)

        response = client.get(f"/jobs/{job_id}")

        assert response.status_code == 202
        self._assert_default_plan(response.json(), 2)

    def test__an_unreadable_table_never_fails_the_submission(
        self, stage_reporting_worker, client: TestClient, caplog
    ):
        stage_reporting_worker["dicts"][RUNTIME_ESTIMATES_DICT_NAME] = {
            RUNTIME_ESTIMATE_TABLE_KEY: {"schema_version": 99}
        }

        with caplog.at_level(logging.WARNING):
            job_id = _submit_running(stage_reporting_worker, client)

        assert "Runtime estimates unavailable: ValidationError" in caplog.text
        self._assert_default_plan(client.get(f"/jobs/{job_id}").json(), 2)


class TestPlanChoiceBeforeTheSpawn:
    def test__a_failed_plan_choice_spawns_no_job(
        self, stage_reporting_worker, client: TestClient, monkeypatch
    ):
        # A spawned job without metadata could never be polled.
        from policyengine_simulation_gateway import job_creation_routes

        def failing_choice(request, *, table):
            msg = "plan choice failed"
            raise RuntimeError(msg)

        monkeypatch.setattr(job_creation_routes, "choose_progress_plan", failing_choice)

        with pytest.raises(RuntimeError, match="plan choice failed"):
            client.post("/simulate/economy/comparison", json=US_NATIONAL_REQUEST)

        assert stage_reporting_worker["func"].last_payload is None


class TestJobWithoutAPlan:
    def test__a_job_submitted_before_plans_reports_elapsed_times_only(
        self, stage_reporting_worker, client: TestClient
    ):
        _store_table(stage_reporting_worker, US_NATIONAL_SEGMENTED)
        job_id = _submit_running(stage_reporting_worker, client)
        del stage_reporting_worker["dicts"][JOB_METADATA_DICT_NAME][job_id][
            "progress_plan"
        ]

        body = client.get(f"/jobs/{job_id}").json()

        assert body["stage"] == "queued"
        assert "progress" not in body
        assert not PLAN_DURATION_FIELDS & set(body)
        assert body["elapsed_seconds"] == 180.0

    def test__a_worker_without_stage_reporting_gets_no_new_fields(
        self, mock_modal, client: TestClient
    ):
        _store_table(mock_modal, US_NATIONAL_SEGMENTED)
        job_id = _submit_running(mock_modal, client)

        body = client.get(f"/jobs/{job_id}").json()

        assert not (PLAN_DURATION_FIELDS | ELAPSED_FIELDS) & set(body)
        assert "progress" not in body
