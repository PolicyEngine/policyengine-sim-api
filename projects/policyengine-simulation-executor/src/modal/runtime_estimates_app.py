"""A scheduled Modal function that computes typical job durations once a day.

Each day it reads the successful production ``run_simulation`` records of
the last 30 days from the central log view in BigQuery, computes the median
and 90th percentile of each kind of run's total time and stage times, and
stores the table in the Modal Dict ``simulation-api-runtime-estimates`` of
its Modal environment, which the gateway reads. The rules are described with
the table's model in ``policyengine_simulation_contract.runtime_estimates``.
A failed run keeps the stored table (``runtime_estimates_job``).

It reads BigQuery as the ``simulation-runtime-estimates`` service account
through Modal workload identity: the workload identity provider admits only
this app's name in the ``main`` and ``staging`` environments, so the name
must stay ``policyengine-simulation-runtime-estimates``. The account's email
and the provider are GitHub repository variables, which the deploy step maps
into its environment and this module bakes into the image; a deploy without
either fails. It is not versioned with the .py bundle: one copy runs per
Modal environment, both reading production records.

Its operation records go to Modal's output only. The logging account's
identity provider doesn't admit this app, so it is given none of the
``OBSERVABILITY_*`` settings, and it exports no traces or metrics.

Each deployment from ``main`` deploys it, after every check, in the
``deploy_runtime_estimates`` job of ``simulation-deploy.reusable.yml``. A
failed deploy there fails the deployment, and in staging skips the
production deployment.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime
from functools import partial

from src.modal.runtime_estimates_image import build_estimates_image

import modal

APP_NAME = "policyengine-simulation-runtime-estimates"
SERVICE_ACCOUNT_EMAIL_ENV = "RUNTIME_ESTIMATES_GOOGLE_SERVICE_ACCOUNT_EMAIL"
WORKLOAD_IDENTITY_PROVIDER_ENV = "RUNTIME_ESTIMATES_GOOGLE_WORKLOAD_IDENTITY_PROVIDER"
# 04:20 UTC each day.
DAILY_SCHEDULE = "20 4 * * *"


def estimates_image_environment() -> dict[str, str]:
    """Return the estimates account and provider to bake into the image.

    Read from the environment ``modal deploy`` runs in, and again in the
    container, where the image provides them. Raise RuntimeError, failing
    the deploy, when either is missing.
    """
    values = {
        name: os.getenv(name, "").strip()
        for name in (SERVICE_ACCOUNT_EMAIL_ENV, WORKLOAD_IDENTITY_PROVIDER_ENV)
    }
    missing = [name for name, value in values.items() if not value]
    if missing:
        msg = f"The runtime estimates app needs {', '.join(missing)}."
        raise RuntimeError(msg)
    return values


app = modal.App(APP_NAME)
estimates_image = build_estimates_image(estimates_image_environment())


@app.function(
    image=estimates_image,
    schedule=modal.Cron(DAILY_SCHEDULE),
    cpu=0.25,
    memory=1024,
    timeout=900,
    # Each attempt reads and replaces the whole table, so a retry is safe.
    retries=2,
    max_containers=1,
)
def refresh_runtime_estimates() -> dict:
    """Compute the runtime estimate table from production runs and store it."""
    # Modal function body: loaded in the container, not at deploy time.
    from policyengine_simulation_contract import (  # noqa: PLC0415
        runtime_estimates_state,
    )
    from policyengine_simulation_observability.observability import (  # noqa: PLC0415
        init_process_observability,
    )
    from src.modal import (  # noqa: PLC0415
        runtime_estimate_records,
        runtime_estimates_job,
    )

    environment = estimates_image_environment()
    runtime = init_process_observability(
        service_name=APP_NAME,
        service_role="runtime_estimates",
        platform="modal",
        environment=os.getenv("MODAL_ENVIRONMENT", "local"),
    )
    try:
        return runtime_estimates_job.refresh_runtime_estimates(
            read_runs=partial(
                runtime_estimate_records.read_production_runs_with_workload_identity,
                workload_identity_provider=environment[WORKLOAD_IDENTITY_PROVIDER_ENV],
                service_account_email=environment[SERVICE_ACCOUNT_EMAIL_ENV],
            ),
            write_table=runtime_estimates_state.put_runtime_estimate_table,
            runtime=runtime,
            now=datetime.now(UTC),
        )
    finally:
        runtime.shutdown()
