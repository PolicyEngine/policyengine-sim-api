"""Reading production run records from the central log view in BigQuery."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest
from policyengine_simulation_contract.job_progress import JobStage
from src.modal import runtime_estimate_records
from src.modal.runtime_estimate_records import (
    PRODUCTION_RUNS_QUERY,
    production_run_from_row,
    read_production_runs,
    workload_identity_credentials,
)
from src.modal.runtime_estimate_statistics import ProductionRun

if TYPE_CHECKING:
    from google.cloud import bigquery

WINDOW_END = datetime(2026, 11, 28, 4, 20, tzinfo=UTC)
WINDOW_START = WINDOW_END - timedelta(days=30)
PROVIDER = (
    "projects/123456/locations/global/workloadIdentityPools/"
    "modal-runtime-estimates/providers/modal-runtime-estimates"
)
SERVICE_ACCOUNT = (
    "simulation-runtime-estimates@policyengine-observability.iam.gserviceaccount.com"
)


class RecordingQueryJob:
    def __init__(self, rows: list[dict]) -> None:
        self.rows = rows
        self.result_timeouts: list[float | None] = []

    def result(self, *, timeout: float | None = None) -> list[dict]:
        self.result_timeouts.append(timeout)
        return self.rows


class RecordingBigQueryClient:
    """Stands in for ``bigquery.Client``: records each query and answers ``rows``."""

    def __init__(self, rows: list[dict]) -> None:
        self.job = RecordingQueryJob(rows)
        self.queries: list[tuple[str, bigquery.QueryJobConfig, str | None]] = []

    def query(
        self,
        query: str,
        *,
        job_config: bigquery.QueryJobConfig,
        location: str | None = None,
    ) -> RecordingQueryJob:
        self.queries.append((query, job_config, location))
        return self.job


def _row(**overrides) -> dict:
    row = {
        "function_call_id": "fc-01",
        "country": "us",
        "region": "state/ca",
        "national_execution": None,
        "duration_ms": 61234.5,
        "job_queue_seconds": None,
        "job_stage_seconds_loading_data": 20.5,
        "job_stage_seconds_baseline": 39.25,
        "job_stage_seconds_policy_change": None,
        "job_stage_seconds_simulating": None,
        "job_stage_seconds_outputs": 1.0,
    }
    return {**row, **overrides}


def test_the_query_reads_only_successful_production_macro_runs() -> None:
    query = PRODUCTION_RUNS_QUERY

    assert "FROM `policyengine-observability.observability_logs._AllLogs`" in query
    # The full log name: entries copied in from another project keep theirs.
    assert (
        "log_name = 'projects/policyengine-observability/logs/"
        "policyengine-api-v1-modal'"
    ) in query
    assert "JSON_VALUE(json_payload, '$.\"event.name\"') = 'operation.completed'" in (
        query
    )
    # Region segments are run_simulation_segment operations, so they drop out.
    assert "JSON_VALUE(json_payload, '$.\"operation.name\"') = 'run_simulation'" in (
        query
    )
    assert "JSON_VALUE(json_payload, '$.outcome') = 'success'" in query
    assert (
        "JSON_VALUE(json_payload, '$.\"deployment.environment.name\"') = 'main'"
    ) in query
    assert "LOWER(JSON_VALUE(json_payload, '$.attributes.scope')) = 'macro'" in query
    assert "timestamp >= @window_start" in query
    assert "timestamp < @window_end" in query


def test_the_query_keeps_one_record_per_job() -> None:
    """A preempted job writes one record per attempt; a log write can repeat."""
    assert (
        "PARTITION BY COALESCE("
        "JSON_VALUE(json_payload, '$.attributes.function_call_id'), insert_id)"
    ) in PRODUCTION_RUNS_QUERY


# The worker records the reform stage as "policy_change": the observability
# library drops every attribute whose key contains "reform".
STAGE_ATTRIBUTES = {
    JobStage.LOADING_DATA: "job_stage_seconds_loading_data",
    JobStage.BASELINE: "job_stage_seconds_baseline",
    JobStage.REFORM: "job_stage_seconds_policy_change",
    JobStage.SIMULATING: "job_stage_seconds_simulating",
    JobStage.OUTPUTS: "job_stage_seconds_outputs",
}


def test_the_query_selects_the_queue_time_and_every_ended_stages_duration() -> None:
    assert set(STAGE_ATTRIBUTES) == set(JobStage) - {JobStage.QUEUED}
    for attribute in STAGE_ATTRIBUTES.values():
        assert (
            f"SAFE_CAST(JSON_VALUE(json_payload, '$.attributes.{attribute}') "
            f"AS FLOAT64) AS {attribute}"
        ) in PRODUCTION_RUNS_QUERY
    assert "job_stage_seconds_reform" not in PRODUCTION_RUNS_QUERY
    assert "job_stage_seconds_queued" not in PRODUCTION_RUNS_QUERY
    assert (
        "SAFE_CAST(JSON_VALUE(json_payload, '$.attributes.job_queue_seconds') "
        "AS FLOAT64) AS job_queue_seconds"
    ) in PRODUCTION_RUNS_QUERY


def test_the_query_leaves_out_local_area_breakdown_runs() -> None:
    """They record the UK as their region but load another dataset."""
    assert (
        "AND JSON_VALUE(json_payload, '$.attributes.breakdown') IS NULL"
    ) in PRODUCTION_RUNS_QUERY


def test_a_row_reads_the_reform_stage_from_its_policy_change_attribute() -> None:
    run = production_run_from_row(_row(job_stage_seconds_policy_change=27.5))

    assert run.stage_seconds[JobStage.REFORM] == 27.5


def test_reading_runs_the_query_for_the_window_with_a_byte_limit() -> None:
    client = RecordingBigQueryClient([_row()])

    runs = read_production_runs(
        client, window_start=WINDOW_START, window_end=WINDOW_END
    )

    ((query, job_config, location),) = client.queries
    assert query == PRODUCTION_RUNS_QUERY
    assert location == "US"
    assert job_config.maximum_bytes_billed == 5 * 1024**3
    assert [
        (parameter.name, parameter.type_, parameter.value)
        for parameter in job_config.query_parameters
    ] == [
        ("window_start", "TIMESTAMP", WINDOW_START),
        ("window_end", "TIMESTAMP", WINDOW_END),
    ]
    assert client.job.result_timeouts == [
        runtime_estimate_records.QUERY_TIMEOUT_SECONDS
    ]
    assert runs == [production_run_from_row(_row())]


def test_a_row_becomes_a_run_in_seconds_with_the_stages_it_measured() -> None:
    run = production_run_from_row(_row(job_queue_seconds=4.5, country=" US "))

    assert run == ProductionRun(
        country="us",
        region="state/ca",
        national_execution=None,
        duration_seconds=61.2345,
        queue_seconds=4.5,
        stage_seconds={
            JobStage.LOADING_DATA: 20.5,
            JobStage.BASELINE: 39.25,
            JobStage.OUTPUTS: 1.0,
        },
    )


def test_a_row_without_a_duration_has_none() -> None:
    run = production_run_from_row(_row(duration_ms=None, country=None))

    assert run.duration_seconds is None
    assert run.country is None


@pytest.mark.parametrize("bad_seconds", [-0.5, float("nan"), float("inf")])
def test_a_negative_or_non_finite_duration_counts_as_absent(bad_seconds) -> None:
    """One bad record must not fail the table's validation, and so the run."""
    run = production_run_from_row(
        _row(
            duration_ms=bad_seconds,
            job_queue_seconds=bad_seconds,
            job_stage_seconds_baseline=bad_seconds,
        )
    )

    assert run.duration_seconds is None
    assert run.queue_seconds is None
    assert JobStage.BASELINE not in run.stage_seconds


def test_credentials_exchange_the_modal_token_and_act_as_the_estimates_account(
    monkeypatch,
) -> None:
    monkeypatch.setenv("MODAL_IDENTITY_TOKEN", "modal-identity-token")

    credentials = workload_identity_credentials(
        workload_identity_provider=PROVIDER, service_account_email=SERVICE_ACCOUNT
    )

    info = credentials.info
    assert info["audience"] == f"//iam.googleapis.com/{PROVIDER}"
    assert info["subject_token_type"] == "urn:ietf:params:oauth:token-type:jwt"
    assert info["token_url"] == "https://sts.googleapis.com/v1/token"
    assert info["service_account_impersonation_url"] == (
        "https://iamcredentials.googleapis.com/v1/projects/-/serviceAccounts/"
        f"{SERVICE_ACCOUNT}:generateAccessToken"
    )
    assert credentials.service_account_email == SERVICE_ACCOUNT
    assert (
        info["subject_token_supplier"].get_subject_token(None, None)
        == "modal-identity-token"
    )


@pytest.mark.parametrize(
    "written_provider",
    [PROVIDER, f"//iam.googleapis.com/{PROVIDER}", f" {PROVIDER}\n"],
)
def test_the_provider_may_be_written_with_or_without_its_audience_prefix(
    written_provider,
) -> None:
    """Both forms the observability library's provider variable accepts work."""
    credentials = workload_identity_credentials(
        workload_identity_provider=written_provider,
        service_account_email=SERVICE_ACCOUNT,
    )

    assert credentials.info["audience"] == f"//iam.googleapis.com/{PROVIDER}"


def test_credentials_without_a_modal_token_refuse_to_refresh(monkeypatch) -> None:
    from google.auth.exceptions import RefreshError

    monkeypatch.delenv("MODAL_IDENTITY_TOKEN", raising=False)
    credentials = workload_identity_credentials(
        workload_identity_provider=PROVIDER, service_account_email=SERVICE_ACCOUNT
    )

    with pytest.raises(RefreshError, match="MODAL_IDENTITY_TOKEN"):
        credentials.info["subject_token_supplier"].get_subject_token(None, None)


def test_the_client_runs_its_jobs_in_the_log_project() -> None:
    from google.auth.credentials import AnonymousCredentials

    client = runtime_estimate_records.bigquery_client(AnonymousCredentials())

    assert client.project == "policyengine-observability"
    assert client.location == "US"
