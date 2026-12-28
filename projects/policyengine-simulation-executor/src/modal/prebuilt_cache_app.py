# pyright: reportAttributeAccessIssue=false
"""Ephemeral Modal application that builds the independent prebuilt cache."""

from __future__ import annotations

from pathlib import Path

from policyengine_simulation_executor.hf_access_validation import (
    HF_MODAL_SECRET_NAME,
    HF_RUNTIME_ENV_NAME,
)
from policyengine_simulation_executor.installed_bundle import load_installed_bundle
from policyengine_simulation_executor.prebuilt_cache import state_sources
from policyengine_simulation_executor.prebuilt_cache.models import (
    BaselinePlanEntry,
    DatasetPlanEntry,
    PrecomputePlan,
    StateDatasetPlanEntry,
)
from policyengine_simulation_executor.prebuilt_cache.precompute import (
    CachePrecomputeFunctions,
    build_dataset_impl,
    build_state_datasets_impl,
    compute_baseline_impl,
    plan_artifacts_impl,
    publish_manifest_impl,
    run_precompute,
    verify_determinism_impl,
)
from policyengine_simulation_executor.prebuilt_cache.store import resolve_cache_bucket
from src.modal.bundle_data import bundle_data_install_command
from src.modal.ca_certificates import GRPC_CA_BUNDLE_ENV, OPERATING_SYSTEM_CA_PACKAGE
from src.modal.static_runtime_files import add_static_runtime_files

import modal

V2_DATA_DIR = "/opt/policyengine/v2-data"
_UV_PROJECT_DIR = str(Path(__file__).resolve().parents[2]) if modal.is_local() else "."
RESOLVED_BUNDLE = load_installed_bundle()

app = modal.App("policyengine-v2-prebuilt-cache")
gcp_secret = modal.Secret.from_name("policyengine-v2-worker-gcp-credentials")
# The read-only Hugging Face credential the other simulation apps mount. The
# US cache reads only the public policyengine/populace-us dataset repository;
# the UK cache reads the UK data with this credential, as the UK worker
# image's install step does.
hf_secret = modal.Secret.from_name(
    HF_MODAL_SECRET_NAME,
    required_keys=[HF_RUNTIME_ENV_NAME],
)
worker_secrets = [gcp_secret, hf_secret]


precompute_image_without_static_files = (
    modal.Image.debian_slim(python_version="3.13")
    # Upgrade Debian's CA store before anything is downloaded, and make grpcio
    # verify servers against it (src/modal/ca_certificates.py).
    .apt_install(OPERATING_SYSTEM_CA_PACKAGE)
    .env(GRPC_CA_BUNDLE_ENV)
    .uv_sync(
        uv_project_dir=_UV_PROJECT_DIR,
        frozen=True,
        extra_options="--only-group modal-simulation-image",
        # The repository's uv release, from .uv-version.
        uv_version="0.13.6",
    )
    # The locked environment already holds .py and the country packages, so
    # the bundle installs only the data, as the v2 worker images do: each
    # country's, since one image builds either country's cache.
    .run_commands(
        bundle_data_install_command(
            RESOLVED_BUNDLE.bundle.policyengine_version,
            countries=("us", "uk"),
            data_dir=V2_DATA_DIR,
        ),
        secrets=[hf_secret],
    )
    .env({"POLICYENGINE_DATA_FOLDER": V2_DATA_DIR})
    .add_local_python_source(
        "src.modal",
        "policyengine_simulation_executor",
        "policyengine_simulation_observability",
        "policyengine_simulation_contract",
        "policyengine_simulation_output_files",
        "policyengine_simulation_persistence",
        copy=True,
    )
)
# A baseline on the UK's dense dataset reads the local-authority names, so
# the image holds the executor's static files, as every v2 image does.
precompute_image = add_static_runtime_files(
    precompute_image_without_static_files, uv_project_dir=_UV_PROJECT_DIR
)


@app.function(
    image=precompute_image,
    cpu=4.0,
    memory=16384,
    timeout=1800,
    secrets=worker_secrets,
)
def plan_artifacts(bucket: str, country: str = "us") -> dict:
    """Plan ``country``'s cache files, marking those ``bucket`` holds."""
    return plan_artifacts_impl(bucket, country).model_dump()


@app.function(
    image=precompute_image,
    cpu=8.0,
    # The split holds one of the state-level dataset's tables in memory at a
    # time; the whole file is 9.8 GB.
    memory=65536,
    timeout=7200,
    secrets=worker_secrets,
)
def split_state_sources(bucket: str) -> list[str]:
    """Store the source file of each state that has none; return those states' codes."""
    return state_sources.split_state_sources(bucket)


@app.function(
    image=precompute_image,
    cpu=8.0,
    memory=65536,
    timeout=7200,
    secrets=worker_secrets,
)
def build_dataset(bucket: str, expected: dict) -> dict:
    """Build and upload the planned dataset ``expected``; return the build result."""
    return build_dataset_impl(
        bucket, DatasetPlanEntry.model_validate(expected)
    ).model_dump()


@app.function(
    image=precompute_image,
    cpu=8.0,
    # The US worker's memory: it prepares a state's year file the same way,
    # from that state's own source file.
    memory=32768,
    timeout=7200,
    secrets=worker_secrets,
)
def build_state_datasets(bucket: str, year: int, expected: list[dict]) -> list[dict]:
    """Build and upload one year's planned state datasets; return their results."""
    entries = tuple(StateDatasetPlanEntry.model_validate(entry) for entry in expected)
    return [
        result.model_dump()
        for result in build_state_datasets_impl(bucket, year, entries)
    ]


@app.function(
    image=precompute_image,
    cpu=8.0,
    memory=32768,
    timeout=3600,
    secrets=worker_secrets,
)
def compute_baseline(bucket: str, expected: dict) -> dict:
    """Calculate and upload the planned baseline ``expected``; return the result."""
    return compute_baseline_impl(
        bucket, BaselinePlanEntry.model_validate(expected)
    ).model_dump()


@app.function(
    image=precompute_image,
    cpu=8.0,
    memory=32768,
    # One probe per baseline level, each a cached load and a fresh
    # calculation, run one after another.
    timeout=7200,
    secrets=worker_secrets,
)
def verify_determinism(bucket: str, plan: dict, probes: list[dict]) -> dict:
    """Recalculate each stored baseline in ``probes``; record a pass for ``plan``.

    The pass is recorded only when every probe matches.
    """
    return verify_determinism_impl(
        bucket,
        PrecomputePlan.model_validate(plan),
        *(BaselinePlanEntry.model_validate(probe) for probe in probes),
    ).model_dump()


@app.function(
    image=precompute_image,
    cpu=2.0,
    memory=8192,
    timeout=600,
    secrets=worker_secrets,
)
def publish_manifest(bucket: str, plan: dict) -> str:
    """Publish the cache manifest for ``plan`` and return its digest."""
    return publish_manifest_impl(bucket, PrecomputePlan.model_validate(plan))


@app.local_entrypoint()
def main(country: str = "us") -> None:
    """Build ``country``'s missing cache files, check determinism, publish the manifest.

    ``country`` is ``us`` or ``uk`` (``--country uk``); each country's
    manifest is published, and its digest printed, on its own.
    """
    run_precompute(
        resolve_cache_bucket(),
        country=country,
        functions=CachePrecomputeFunctions(
            plan_artifacts=plan_artifacts,
            split_state_sources=split_state_sources,
            build_dataset=build_dataset,
            build_state_datasets=build_state_datasets,
            compute_baseline=compute_baseline,
            verify_determinism=verify_determinism,
            publish_manifest=publish_manifest,
        ),
    )
