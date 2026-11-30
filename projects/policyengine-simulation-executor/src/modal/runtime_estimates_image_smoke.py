"""Pre-merge image smoke: import the runtime estimates app's modules in its image.

The image is the deployed estimates image without its last layer, the
estimates account and provider, which only the deploy step has. The smoke
imports what the scheduled function imports when it runs, builds a BigQuery
client with no credentials, which sends nothing, and starts and stops the
observability runtime. It reads no run record and writes no table.

Usage:
    uv run --frozen modal run --env=staging src/modal/runtime_estimates_image_smoke.py
"""

from __future__ import annotations

import importlib

from src.modal.runtime_estimates_image import build_estimates_image

import modal

SMOKE_APP_NAME = "policyengine-simulation-runtime-estimates-smoke"
# What ``refresh_runtime_estimates`` imports in the container, and the
# BigQuery client library ``runtime_estimate_records`` imports when it reads.
ESTIMATES_FUNCTION_MODULES = (
    "google.cloud.bigquery",
    "policyengine_simulation_contract.runtime_estimates_state",
    "policyengine_simulation_observability.observability",
    "src.modal.runtime_estimate_records",
    "src.modal.runtime_estimates_job",
)

app = modal.App(SMOKE_APP_NAME)
smoke_image = build_estimates_image({})


@app.function(image=smoke_image, timeout=600)
def import_estimates_modules() -> list[str]:
    """Import the scheduled function's modules and build its clients offline."""
    credentials = importlib.import_module("google.auth.credentials")
    for module_name in ESTIMATES_FUNCTION_MODULES:
        importlib.import_module(module_name)
    records = importlib.import_module("src.modal.runtime_estimate_records")
    records.bigquery_client(credentials.AnonymousCredentials())
    observability = importlib.import_module(
        "policyengine_simulation_observability.observability"
    )
    runtime = observability.init_process_observability(
        service_name=SMOKE_APP_NAME,
        service_role="runtime_estimates_smoke",
        platform="modal",
        environment="smoke",
    )
    runtime.shutdown()
    return list(ESTIMATES_FUNCTION_MODULES)


@app.local_entrypoint()
def main() -> None:
    """Run the image smoke remotely and print its report."""
    imported = import_estimates_modules.remote()
    print(imported)  # noqa: T201  # Modal local entrypoint: runs locally, and stdout is the smoke's report
    print("runtime estimates image smoke OK")  # noqa: T201  # Modal local entrypoint: runs locally, and stdout is the smoke's report
