"""Runtime estimates on a running job's status (``GET /jobs/{job_id}``).

The scheduled estimates app stores typical durations per kind of run; the
gateway adds them, with the server-measured elapsed times, to a running
job's status, and places each stage at its measured share of run time.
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
from policyengine_simulation_gateway import job_status_routes

JOB_METADATA_DICT_NAME = "simulation-api-job-metadata"
SUBMITTED_AT = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)
ANSWERED_AT = SUBMITTED_AT + timedelta(minutes=3)
ESTIMATE_FIELDS = {
    "expected_duration_seconds",
    "expected_duration_p90_seconds",
    "stage_expected_seconds",
    "elapsed_seconds",
    "stage_elapsed_seconds",
    "estimate_sample_count",
}
US_NATIONAL_REQUEST = {"country": "us", "scope": "macro", "reform": {}}


def _duration(median_seconds: float, p90_seconds: float | None = None):
    return DurationEstimate(
        median_seconds=median_seconds,
        p90_seconds=median_seconds if p90_seconds is None else p90_seconds,
        sample_count=400,
    )


US_NATIONAL_SEGMENTED = RuntimeEstimate(
    country="us",
    region_type="national",
    run_type=JobExecution.SEGMENTED,
    includes_queue_time=True,
    total=_duration(600.0, 900.0),
    stages={
        JobStage.QUEUED: _duration(30.0),
        JobStage.LOADING_DATA: _duration(30.0),
        JobStage.SIMULATING: _duration(510.0),
        JobStage.OUTPUTS: _duration(30.0),
    },
)
US_MONOLITHIC = RuntimeEstimate(
    country="us",
    region_type=None,
    run_type=JobExecution.MONOLITHIC,
    includes_queue_time=True,
    total=_duration(200.0, 400.0),
    stages={
        JobStage.QUEUED: _duration(20.0),
        JobStage.LOADING_DATA: _duration(40.0),
        JobStage.BASELINE: _duration(60.0),
        JobStage.REFORM: _duration(60.0),
        JobStage.OUTPUTS: _duration(20.0),
    },
)


def _store_table(mock_modal, *estimates, computed_at=SUBMITTED_AT) -> None:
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


class TestRunningJobWithAnEstimate:
    def test__a_queued_job_reports_its_kinds_typical_durations(
        self, stage_reporting_worker, client: TestClient
    ):
        _store_table(stage_reporting_worker, US_NATIONAL_SEGMENTED)
        job_id = _submit_running(stage_reporting_worker, client)

        response = client.get(f"/jobs/{job_id}")

        assert response.status_code == 202
        body = response.json()
        assert body["stage"] == "queued"
        assert {key: body[key] for key in ESTIMATE_FIELDS} == {
            "expected_duration_seconds": 600.0,
            "expected_duration_p90_seconds": 900.0,
            "stage_expected_seconds": 30.0,
            "elapsed_seconds": 180.0,
            "stage_elapsed_seconds": 180.0,
            "estimate_sample_count": 400,
        }
        assert body["progress"] == 0
        assert body["progress_max"] == 4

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

    def test__the_workers_run_type_chooses_the_estimate(
        self, stage_reporting_worker, client: TestClient
    ):
        _store_table(stage_reporting_worker, US_NATIONAL_SEGMENTED, US_MONOLITHIC)
        job_id = _submit_running(stage_reporting_worker, client)
        _store_record(
            stage_reporting_worker,
            job_id,
            stage=JobStage.BASELINE,
            execution=JobExecution.MONOLITHIC,
        )

        body = client.get(f"/jobs/{job_id}").json()

        # The US's estimate across region types, as no national monolithic
        # estimate exists: 60 of 200 seconds pass before the baseline.
        assert body["expected_duration_seconds"] == 200.0
        assert body["stage_expected_seconds"] == 60.0
        assert body["progress"] == 30
        assert body["progress_max"] == 59

    @pytest.mark.parametrize("outcome", ["complete", "failed"])
    def test__a_finished_job_reports_no_estimate(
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
        assert not ESTIMATE_FIELDS & set(body)


class TestRunningJobWithoutAnEstimate:
    def test__a_kind_without_an_estimate_keeps_the_fixed_percents(
        self, stage_reporting_worker, client: TestClient
    ):
        _store_table(stage_reporting_worker, US_NATIONAL_SEGMENTED)
        job_id = _submit_running(
            stage_reporting_worker, client, {"country": "uk", "scope": "macro"}
        )

        body = client.get(f"/jobs/{job_id}").json()

        assert not ESTIMATE_FIELDS & set(body)
        assert body["progress"] == 0
        assert body["progress_max"] == 24

    def test__a_job_without_a_stored_kind_gets_no_estimate(
        self, stage_reporting_worker, client: TestClient
    ):
        _store_table(stage_reporting_worker, US_NATIONAL_SEGMENTED)
        job_id = _submit_running(stage_reporting_worker, client)
        del stage_reporting_worker["dicts"][JOB_METADATA_DICT_NAME][job_id]["run_kind"]

        body = client.get(f"/jobs/{job_id}").json()

        assert not ESTIMATE_FIELDS & set(body)
        assert body["progress_max"] == 24

    def test__a_worker_without_stage_reporting_gets_no_estimate(
        self, mock_modal, client: TestClient
    ):
        _store_table(mock_modal, US_NATIONAL_SEGMENTED)
        job_id = _submit_running(mock_modal, client)

        body = client.get(f"/jobs/{job_id}").json()

        assert not ESTIMATE_FIELDS & set(body)
        assert "progress" not in body

    def test__no_stored_table_keeps_the_fixed_percents(
        self, stage_reporting_worker, client: TestClient
    ):
        job_id = _submit_running(stage_reporting_worker, client)

        body = client.get(f"/jobs/{job_id}").json()

        assert not ESTIMATE_FIELDS & set(body)
        assert body["progress_max"] == 2

    def test__a_table_older_than_three_days_counts_as_missing(
        self, stage_reporting_worker, client: TestClient
    ):
        _store_table(
            stage_reporting_worker,
            US_NATIONAL_SEGMENTED,
            computed_at=ANSWERED_AT - timedelta(days=3, seconds=1),
        )
        job_id = _submit_running(stage_reporting_worker, client)

        body = client.get(f"/jobs/{job_id}").json()

        assert not ESTIMATE_FIELDS & set(body)
        assert body["progress"] == 0
        assert body["progress_max"] == 2

    def test__an_infinite_duration_in_the_table_never_fails_the_poll(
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
        body = response.json()
        assert body["expected_duration_seconds"] == 600.0
        assert "expected_duration_p90_seconds" not in body

    def test__an_unreadable_table_never_fails_the_poll(
        self, stage_reporting_worker, client: TestClient, caplog
    ):
        stage_reporting_worker["dicts"][RUNTIME_ESTIMATES_DICT_NAME] = {
            RUNTIME_ESTIMATE_TABLE_KEY: {"schema_version": 99}
        }
        job_id = _submit_running(stage_reporting_worker, client)

        with caplog.at_level(logging.WARNING):
            response = client.get(f"/jobs/{job_id}")

        assert response.status_code == 202
        body = response.json()
        assert body["stage"] == "queued"
        assert body["progress_max"] == 2
        assert not ESTIMATE_FIELDS & set(body)
        assert "Runtime estimates unavailable: ValidationError" in caplog.text
