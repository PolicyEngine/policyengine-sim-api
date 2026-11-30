"""Read production run records from the central log view in BigQuery.

Every ``run_simulation`` call writes one ``operation.completed`` record to
the central log bucket in ``policyengine-observability``, which Log
Analytics links to BigQuery as the view ``observability_logs._AllLogs``
(location US). The scheduled estimates app reads it as the
``simulation-runtime-estimates`` service account, through Modal workload
identity: Modal's identity token for this app is exchanged at Google's
token service for the workload identity provider that admits only this app,
and the result acts as that account. No key or Modal secret is involved.

The account can run BigQuery jobs in the project and read the linked
dataset, and nothing else. It reads results through the BigQuery REST API:
the Storage Read API would need a role it doesn't have.
"""

from __future__ import annotations

import math
import os
from typing import TYPE_CHECKING, Protocol

from google.auth import identity_pool
from google.auth.exceptions import RefreshError
from policyengine_simulation_contract.job_progress import JobStage
from policyengine_simulation_contract.job_stage_telemetry import (
    job_stage_seconds_attribute,
)
from src.modal.runtime_estimate_statistics import ProductionRun

if TYPE_CHECKING:
    from datetime import datetime

    from google.auth.credentials import Credentials
    from google.cloud import bigquery

RUN_RECORDS_PROJECT = "policyengine-observability"
RUN_RECORDS_LOCATION = "US"
RUN_RECORDS_VIEW = "policyengine-observability.observability_logs._AllLogs"
# The full log name. Entries the API v1 sink copies in from another project
# keep that project in theirs, so they never match it.
RUN_RECORDS_LOG_NAME = (
    "projects/policyengine-observability/logs/policyengine-api-v1-modal"
)
# A 30-day scan read 0.82 GB on 2026-11-27.
MAXIMUM_BYTES_BILLED = 5 * 1024**3
QUERY_TIMEOUT_SECONDS = 300.0

MODAL_IDENTITY_TOKEN_ENV = "MODAL_IDENTITY_TOKEN"  # noqa: S105  # the variable's name, not a token
_JWT_SUBJECT_TOKEN_TYPE = "urn:ietf:params:oauth:token-type:jwt"  # noqa: S105  # a token type name
_STS_TOKEN_URL = "https://sts.googleapis.com/v1/token"  # noqa: S105  # Google's token service address
_CLOUD_PLATFORM_SCOPE = "https://www.googleapis.com/auth/cloud-platform"
_AUDIENCE_PREFIX = "//iam.googleapis.com/"

# Every stage a worker can end; ``queued`` comes from ``job_queue_seconds``.
_MEASURED_STAGES = tuple(stage for stage in JobStage if stage is not JobStage.QUEUED)


def _number_attribute(name: str) -> str:
    return (
        f"  SAFE_CAST(JSON_VALUE(json_payload, '$.attributes.{name}') "
        f"AS FLOAT64) AS {name}"
    )


_STAGE_COLUMNS = ",\n".join(
    _number_attribute(job_stage_seconds_attribute(stage)) for stage in _MEASURED_STAGES
)

_CALL_ID = "JSON_VALUE(json_payload, '$.attributes.function_call_id')"

# One row per job: Modal runs a preempted call again under the same call id,
# and only the successful attempt's record passes the outcome filter, but a
# repeated log write would otherwise count it twice. A record without a call
# id keeps its own row. UK local-area breakdown runs are left out: they
# record the UK as their region but load the local-area dataset. Built from
# this module's constants only.
PRODUCTION_RUNS_QUERY = f"""SELECT
  {_CALL_ID} AS function_call_id,
  LOWER(JSON_VALUE(json_payload, '$.attributes.country')) AS country,
  JSON_VALUE(json_payload, '$.attributes.region') AS region,
  JSON_VALUE(json_payload, '$.attributes.national_execution') AS national_execution,
  SAFE_CAST(JSON_VALUE(json_payload, '$.duration_ms') AS FLOAT64) AS duration_ms,
{_number_attribute("job_queue_seconds")},
{_STAGE_COLUMNS}
FROM `{RUN_RECORDS_VIEW}`
WHERE log_name = '{RUN_RECORDS_LOG_NAME}'
  AND timestamp >= @window_start
  AND timestamp < @window_end
  AND JSON_VALUE(json_payload, '$."event.name"') = 'operation.completed'
  AND JSON_VALUE(json_payload, '$."operation.name"') = 'run_simulation'
  AND JSON_VALUE(json_payload, '$.outcome') = 'success'
  AND JSON_VALUE(json_payload, '$."deployment.environment.name"') = 'main'
  AND LOWER(JSON_VALUE(json_payload, '$.attributes.scope')) = 'macro'
  AND JSON_VALUE(json_payload, '$.attributes.breakdown') IS NULL
QUALIFY ROW_NUMBER() OVER (
  PARTITION BY COALESCE({_CALL_ID}, insert_id)
  ORDER BY timestamp DESC
) = 1
"""  # noqa: S608  # built from this module's constants; the window is a parameter


class QueryRow(Protocol):
    """One result row: a ``bigquery.Row``, or a dict in tests."""

    def get(self, key: str, default: object = None, /) -> object:
        """Return the column's value, or ``default`` without that column."""
        ...


class _ModalIdentityTokenSupplier:
    """Supplies the Modal identity token, which Modal sets in each container.

    google-auth calls only ``get_subject_token`` and never checks the type.
    It isn't a ``SubjectTokenSupplier`` subclass: rule
    ``sim.quality.runtime-evaluated-models-resolve`` keeps every class under
    ``src/modal`` to standard-library bases.
    """

    def get_subject_token(self, context: object, request: object) -> str:
        """Return the container's Modal identity token, or refuse to refresh."""
        del context, request
        token = os.getenv(MODAL_IDENTITY_TOKEN_ENV)
        if not token:
            msg = f"No Modal identity token in {MODAL_IDENTITY_TOKEN_ENV}."
            raise RefreshError(msg)
        return token


def workload_identity_credentials(
    *, workload_identity_provider: str, service_account_email: str
) -> identity_pool.Credentials:
    """Return credentials that act as ``service_account_email`` through Modal.

    ``workload_identity_provider`` is the provider's resource name,
    ``projects/<number>/locations/global/workloadIdentityPools/<pool>/providers/<provider>``,
    with or without the ``//iam.googleapis.com/`` prefix of its audience.
    Nothing is requested until the credentials are first used.
    """
    provider = workload_identity_provider.strip().removeprefix(_AUDIENCE_PREFIX)
    return identity_pool.Credentials(
        audience=f"{_AUDIENCE_PREFIX}{provider}",
        subject_token_type=_JWT_SUBJECT_TOKEN_TYPE,
        token_url=_STS_TOKEN_URL,
        subject_token_supplier=_ModalIdentityTokenSupplier(),
        service_account_impersonation_url=(
            "https://iamcredentials.googleapis.com/v1/projects/-/serviceAccounts/"
            f"{service_account_email}:generateAccessToken"
        ),
        scopes=[_CLOUD_PLATFORM_SCOPE],
    )


def bigquery_client(credentials: Credentials) -> bigquery.Client:
    """Return a client whose query jobs run, and are billed, in the log project."""
    from google.cloud import bigquery

    return bigquery.Client(
        project=RUN_RECORDS_PROJECT,
        credentials=credentials,
        location=RUN_RECORDS_LOCATION,
    )


def read_production_runs(
    client: bigquery.Client, *, window_start: datetime, window_end: datetime
) -> list[ProductionRun]:
    """Return one run per successful production job that ended in the window."""
    from google.cloud import bigquery

    job_config = bigquery.QueryJobConfig(
        query_parameters=[
            bigquery.ScalarQueryParameter("window_start", "TIMESTAMP", window_start),
            bigquery.ScalarQueryParameter("window_end", "TIMESTAMP", window_end),
        ],
        maximum_bytes_billed=MAXIMUM_BYTES_BILLED,
    )
    job = client.query(
        PRODUCTION_RUNS_QUERY, job_config=job_config, location=RUN_RECORDS_LOCATION
    )
    return [
        production_run_from_row(row)
        for row in job.result(timeout=QUERY_TIMEOUT_SECONDS)
    ]


def read_production_runs_with_workload_identity(
    *,
    workload_identity_provider: str,
    service_account_email: str,
    window_start: datetime,
    window_end: datetime,
) -> list[ProductionRun]:
    """Read the window's runs as ``service_account_email``, through Modal."""
    credentials = workload_identity_credentials(
        workload_identity_provider=workload_identity_provider,
        service_account_email=service_account_email,
    )
    return read_production_runs(
        bigquery_client(credentials),
        window_start=window_start,
        window_end=window_end,
    )


def production_run_from_row(row: QueryRow) -> ProductionRun:
    """Return the run one query row describes, its durations in seconds.

    A duration that isn't a finite, non-negative number counts as absent.
    """
    duration_ms = _optional_duration(row.get("duration_ms"))
    country = row.get("country")
    stage_seconds: dict[JobStage, float] = {}
    for stage in _MEASURED_STAGES:
        seconds = _optional_duration(row.get(job_stage_seconds_attribute(stage)))
        if seconds is not None:
            stage_seconds[stage] = seconds
    return ProductionRun(
        country=country.strip().lower() if isinstance(country, str) else None,
        region=_optional_text(row.get("region")),
        national_execution=_optional_text(row.get("national_execution")),
        duration_seconds=None if duration_ms is None else duration_ms / 1000,
        queue_seconds=_optional_duration(row.get("job_queue_seconds")),
        stage_seconds=stage_seconds,
    )


def _optional_duration(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    if not math.isfinite(value) or value < 0:
        return None
    return float(value)


def _optional_text(value: object) -> str | None:
    return value if isinstance(value, str) else None
