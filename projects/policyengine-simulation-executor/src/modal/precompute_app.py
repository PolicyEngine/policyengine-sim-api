"""Ephemeral precompute app: fill the artifact store for the installed bundle.

Modal plumbing only — every function body lives in
``policyengine_simulation_executor.precompute`` (the deployed app's split:
thin decorated wrappers, library implementations). Run as a `modal run`
(no deploy):

    uv run modal run --env=staging src/modal/precompute_app.py
    uv run modal run --env=staging src/modal/precompute_app.py --force
    uv run modal run --env=staging src/modal/precompute_app.py --country uk

``--country`` (default ``us``) picks the country whose level handlers plan
the run. Each whole dataset's year file is built in one container. For the
US, one container splits the state-level dataset into a source file per state
the first time a release uses that dataset, and each state's year file is then
prepared from its own source file in a container of its own, requesting 32 GiB
as a worker does. Each current-law baseline is computed in its own container,
requesting 8 CPUs and 32 GiB. See the library module for the idempotency,
``--force``, and determinism-check semantics.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

from src.modal.app import (
    build_runtime_simulation_image,
    gcp_secret,
    hf_secret,
)

import modal

if TYPE_CHECKING:
    from policyengine_simulation_executor.precompute_models import RemoteFunction

app = modal.App("policyengine-simulation-precompute")

precompute_image = build_runtime_simulation_image().add_local_python_source(
    "src.modal",
    "policyengine_simulation_executor",
    "policyengine_simulation_observability",
    "policyengine_simulation_contract",
    copy=True,
)

_worker_secrets = [gcp_secret, hf_secret]


# Wrapper signatures use plain dicts: they sit on Modal's serialization
# boundary. Every structured value validates into the strict
# precompute_models schema on the way in and dumps back to a dict on the
# way out (bare strings — the bucket, publish_manifest's digest — cross
# as-is), so planner/worker shape drift fails loudly at the edge.


@app.function(
    image=precompute_image,
    cpu=4.0,
    memory=16384,
    timeout=1800,
    secrets=_worker_secrets,
)
def plan_artifacts(bucket: str, country: str) -> dict:
    """Return a country's dumped ``PrecomputePlan``: its files and their presence."""
    from policyengine_simulation_executor.precompute import (  # noqa: PLC0415  # Modal function body: loaded in the precompute worker, not at deploy time
        plan_artifacts_impl,
    )

    return plan_artifacts_impl(bucket, country).model_dump()


@app.function(
    image=precompute_image,
    cpu=8.0,
    # The split holds one of the state-level dataset's tables in memory at a
    # time; the whole file is 9.8 GB.
    memory=65536,
    timeout=2 * 60 * 60,
    secrets=_worker_secrets,
)
def split_state_sources(bucket: str) -> list[str]:
    """Store the source file of each state that has none; return those states' codes."""
    from policyengine_simulation_executor.prebuilt_cache import (  # noqa: PLC0415  # Modal function body: loaded in the precompute worker, not at deploy time
        state_sources,
    )

    return state_sources.split_state_sources(bucket)


@app.function(
    image=precompute_image,
    cpu=8.0,
    memory=65536,
    timeout=2 * 60 * 60,
    secrets=_worker_secrets,
)
def build_dataset(bucket: str, expected: dict) -> dict:
    """Build and upload one whole dataset's year file.

    Raises if the year file's identity resolved in this container differs from
    the planned one, so planner/worker drift cannot upload under the wrong key.
    """
    from policyengine_simulation_executor.precompute import (  # noqa: PLC0415  # Modal function body: loaded in the precompute worker, not at deploy time
        build_year_files_impl,
    )
    from policyengine_simulation_executor.precompute_models import (  # noqa: PLC0415  # Modal function body: loaded in the precompute worker, not at deploy time
        YearFilePlanEntry,
    )

    entry = YearFilePlanEntry.model_validate(expected)
    (result,) = build_year_files_impl(bucket, entry.year, [entry])
    return result.model_dump()


@app.function(
    image=precompute_image,
    cpu=8.0,
    # The simulation workers' memory: they prepare a state's year file the
    # same way, from that state's own source file.
    memory=32768,
    timeout=2 * 60 * 60,
    secrets=_worker_secrets,
)
def build_state_datasets(bucket: str, year: int, expected: list[dict]) -> list[dict]:
    """Build and upload a year's subset year files of one dataset, such as one state's.

    Raises if a file's key resolved in this container differs from the
    planned one, so planner/worker drift cannot upload under the wrong key.
    """
    from policyengine_simulation_executor.precompute import (  # noqa: PLC0415  # Modal function body: loaded in the precompute worker, not at deploy time
        build_year_files_impl,
    )
    from policyengine_simulation_executor.precompute_models import (  # noqa: PLC0415  # Modal function body: loaded in the precompute worker, not at deploy time
        YearFilePlanEntry,
    )

    entries = [YearFilePlanEntry.model_validate(entry) for entry in expected]
    return [
        result.model_dump() for result in build_year_files_impl(bucket, year, entries)
    ]


@app.function(
    image=precompute_image,
    cpu=8.0,
    memory=32768,
    timeout=3600,
    secrets=_worker_secrets,
)
def compute_baseline(bucket: str, expected: dict) -> dict:
    """Compute and upload one current-law baseline's output."""
    from policyengine_simulation_executor.precompute import (  # noqa: PLC0415  # Modal function body: loaded in the precompute worker, not at deploy time
        compute_baseline_impl,
    )
    from policyengine_simulation_executor.precompute_models import (  # noqa: PLC0415  # Modal function body: loaded in the precompute worker, not at deploy time
        BaselinePlanEntry,
    )

    return compute_baseline_impl(
        bucket, BaselinePlanEntry.model_validate(expected)
    ).model_dump()


@app.function(
    image=precompute_image,
    cpu=8.0,
    memory=32768,
    timeout=3600,
    secrets=_worker_secrets,
)
def verify_determinism(bucket: str, expected: dict) -> dict:
    """Recompute one stored baseline afresh and report columns that differ."""
    from policyengine_simulation_executor.precompute import (  # noqa: PLC0415  # Modal function body: loaded in the precompute worker, not at deploy time
        verify_determinism_impl,
    )
    from policyengine_simulation_executor.precompute_models import (  # noqa: PLC0415  # Modal function body: loaded in the precompute worker, not at deploy time
        BaselinePlanEntry,
    )

    return verify_determinism_impl(
        bucket, BaselinePlanEntry.model_validate(expected)
    ).model_dump()


@app.function(
    image=precompute_image,
    cpu=2.0,
    memory=8192,
    timeout=600,
    secrets=_worker_secrets,
)
def publish_manifest(bucket: str, plan: dict) -> str:
    """Write the deploy manifest for ``plan`` to the store and return its digest."""
    from policyengine_simulation_executor.precompute import (  # noqa: PLC0415  # Modal function body: loaded in the precompute worker, not at deploy time
        publish_manifest_impl,
    )
    from policyengine_simulation_executor.precompute_models import (  # noqa: PLC0415  # Modal function body: loaded in the precompute worker, not at deploy time
        PrecomputePlan,
    )

    return publish_manifest_impl(bucket, PrecomputePlan.model_validate(plan))


@app.local_entrypoint()
def main(*, force: bool = False, country: str = "us") -> None:
    """Fill the store for a country's bundle; ``--force`` recomputes stored files."""
    from policyengine_simulation_executor.artifact_store import (  # noqa: PLC0415  # local entrypoint: loaded only when the precompute runs
        resolve_bucket_name,
    )
    from policyengine_simulation_executor.precompute import (  # noqa: PLC0415  # local entrypoint: loaded only when the precompute runs
        PrecomputeFunctions,
        run_precompute,
    )

    run_precompute(
        resolve_bucket_name(),
        country=country,
        force=force,
        # Pyright types each decorated function as a modal.Function whose
        # `remote` and `spawn` take that function's own parameters, which it
        # doesn't accept for RemoteFunction's `*args: Any`. At run time each is
        # a Modal function, called with its own arguments.
        functions=PrecomputeFunctions(
            plan_artifacts=cast("RemoteFunction", plan_artifacts),
            split_state_sources=cast("RemoteFunction", split_state_sources),
            build_dataset=cast("RemoteFunction", build_dataset),
            build_state_datasets=cast("RemoteFunction", build_state_datasets),
            compute_baseline=cast("RemoteFunction", compute_baseline),
            verify_determinism=cast("RemoteFunction", verify_determinism),
            publish_manifest=cast("RemoteFunction", publish_manifest),
        ),
    )
