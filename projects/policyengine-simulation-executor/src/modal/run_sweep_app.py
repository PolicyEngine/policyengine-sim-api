"""A scheduled Modal function that fails the runs nothing will finish.

Every ten minutes it lists API v1's report runs, simulation runs,
household jobs, simulation runs' cliff results and household runs' extra
calculations that have been pending or running for at least ten minutes,
counted from a run's, cliff result's or extra calculation's first claim or,
while it is pending, from its creation (a budget window's
year from when its call was recorded), and from a household job's creation.
It asks Modal for the status of each recorded call and marks a run or job
failed once its call has ended, and fails a pending one that has no call
recorded, because nothing will run it.
It also fails any still unfinished 24 hours after it was created or started,
longer than any Modal call of it can run, whatever Modal reports. A failed
year of a budget window fails its window, and a window no year has
advanced for ten minutes is finished from its years, or failed as stalled.
Its result counts runs, household jobs, cliff results and extra calculations
together, and the
windows it finished. It connects as the Modal worker
role, from the same Modal secret the v2 coordinator, workers and household
functions use. This application is not versioned with the .py bundle: one
copy runs per Modal environment.

Each deployment from ``main`` deploys it to its Modal environment after
every check, in ``publish_stage12_v2_default``, once that job has moved the
Stage 12 v2 default (when the release is newer) and checked that a reader
resolves it (``simulation-deploy.reusable.yml``); if this deploy fails,
that job puts the previous default back. Modal refuses the deployment
while the Modal secret is missing from that environment.

The same application holds ``delete_replaced_inline_household_jobs``,
which has no schedule: the same job runs it once with ``modal run``, after
deploying the sweep, to delete each job of a household given in the
request that finished more than ten minutes ago and whose versions are not
those of a household function in the v2 default or in the version before it
(``stage12_runtime.inline_household_jobs``). It reads the v2
version manifest of its own Modal environment, and connects with the same
Modal secret; if it fails, that job puts the previous default back too.
"""

from __future__ import annotations

from dataclasses import asdict
from pathlib import Path

from policyengine_simulation_executor.stage12_runtime.report_run_access import (
    MODAL_WORKER_DATABASE_SECRET_NAME,
    MODAL_WORKER_DATABASE_URL_ENV,
)
from src.modal.ca_certificates import GRPC_CA_BUNDLE_ENV, OPERATING_SYSTEM_CA_PACKAGE

import modal

APP_NAME = "policyengine-simulation-run-sweep"
_UV_PROJECT_DIR = str(Path(__file__).resolve().parents[2]) if modal.is_local() else "."

app = modal.App(APP_NAME)
modal_worker_database_secret = modal.Secret.from_name(
    MODAL_WORKER_DATABASE_SECRET_NAME,
    required_keys=[MODAL_WORKER_DATABASE_URL_ENV],
)
sweep_image = (
    modal.Image.debian_slim(python_version="3.13")
    # The same CA store and locked packages as the v2 images, without the
    # bundle's data, which the sweep never reads.
    .apt_install(OPERATING_SYSTEM_CA_PACKAGE)
    .env(GRPC_CA_BUNDLE_ENV)
    .uv_sync(
        uv_project_dir=_UV_PROJECT_DIR,
        frozen=True,
        extra_options="--only-group modal-simulation-image",
        # The repository's uv release, from .uv-version.
        uv_version="0.13.6",
    )
    .add_local_python_source(
        # This module imports src.modal, so the container needs it too.
        "src.modal",
        "policyengine_simulation_executor",
        "policyengine_simulation_observability",
        "policyengine_simulation_contract",
        "policyengine_simulation_persistence",
        "policyengine_stage12_persistence",
        copy=True,
    )
)


@app.function(
    image=sweep_image,
    schedule=modal.Cron("*/10 * * * *"),
    cpu=0.25,
    memory=512,
    timeout=600,
    retries=0,
    max_containers=1,
    secrets=[modal_worker_database_secret],
)
def sweep_stuck_runs() -> dict:
    """Fail stuck runs, jobs, cliff results, extra calculations and windows."""
    from policyengine_simulation_executor.stage12_runtime import (  # noqa: PLC0415  # Modal function body: loaded in the container, not at deploy time
        report_run_access,
        run_sweep,
    )

    summary = run_sweep.sweep_stuck_runs(
        report_run_access.report_run_store(),
        windows=report_run_access.budget_window_store(),
    )
    return asdict(summary)


@app.function(
    image=sweep_image,
    cpu=0.25,
    memory=512,
    timeout=600,
    retries=0,
    max_containers=1,
    secrets=[modal_worker_database_secret],
)
def delete_replaced_inline_household_jobs() -> dict:
    """Delete the finished inline household jobs of versions the default replaced."""
    from policyengine_simulation_contract.stage12_manifest import (  # noqa: PLC0415  # Modal function body: loaded in the container, not at deploy time
        V2_VERSION_MANIFEST_NAME,
    )
    from policyengine_simulation_executor.stage12_runtime import (  # noqa: PLC0415  # Modal function body: loaded in the container, not at deploy time
        inline_household_jobs,
        report_run_access,
    )

    deleted = inline_household_jobs.delete_inline_household_jobs_of_replaced_versions(
        report_run_access.inline_household_job_store(),
        modal.Dict.from_name(V2_VERSION_MANIFEST_NAME, create_if_missing=False),
    )
    print(  # noqa: T201  # run once by the deploy: its output is the deploy step's log
        f"Deleted {deleted} finished inline household jobs of replaced versions"
    )
    return {"deleted": deleted}
