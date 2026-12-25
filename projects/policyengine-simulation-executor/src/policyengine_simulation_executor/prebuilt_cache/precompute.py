"""Build and publish one country's independent prebuilt cache (US or UK).

The steps live in precompute_planning, precompute_datasets and
precompute_baselines. This module runs them, builds and publishes the
manifest, and re-exports their public names.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal, cast

from .models import (
    STATE_BASELINE_LEVEL,
    BaselineBuildResult,
    BaselinePlanEntry,
    CacheManifest,
    CacheManifestEntry,
    DatasetBuildResult,
    DeterminismVerdict,
    ManifestArtifact,
    PrecomputePlan,
    StateBaselineManifestArtifact,
    StateDatasetBuildResult,
    StateDatasetManifestArtifact,
)
from .precompute_baselines import compute_baseline_impl, verify_determinism_impl
from .precompute_datasets import build_dataset_impl, build_state_datasets_impl
from .precompute_planning import (
    DETERMINISM_SCHEMA,
    determinism_record,
    determinism_record_path,
    expected_cache_contents,
    plan_artifacts_impl,
    select_work,
)
from .store import PrebuiltCacheStore

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    import modal

__all__ = [
    "DETERMINISM_SCHEMA",
    "MANIFEST_DIGEST_PREFIX",
    "CachePrecomputeFunctions",
    "build_dataset_impl",
    "build_manifest",
    "build_state_datasets_impl",
    "compute_baseline_impl",
    "determinism_record",
    "determinism_record_path",
    "expected_cache_contents",
    "manifest_digest_line",
    "plan_artifacts_impl",
    "publish_manifest_impl",
    "run_precompute",
    "select_work",
    "verify_determinism_impl",
]

MANIFEST_DIGEST_PREFIX = "PREBUILT_CACHE_MANIFEST_DIGEST="


def manifest_digest_line(digest: str) -> str:
    """Return the output line that reports the published manifest digest."""
    return f"{MANIFEST_DIGEST_PREFIX}{digest}"


def build_manifest(plan: PrecomputePlan, store: PrebuiltCacheStore) -> CacheManifest:
    """List every planned file with the digest and size the bucket reports.

    Datasets, then the region groups' and whole datasets' baselines, then
    state datasets, then state baselines, each in plan order. Each entry
    records the prebuilt folder the worker image places it in. The manifest
    names the plan's country. Raises ``ValueError`` for a plan whose entries
    name no country or more than one.
    """
    country = _plan_country(plan)
    group_baselines = [
        entry for entry in plan.baselines if entry.level != STATE_BASELINE_LEVEL
    ]
    state_baselines = [
        entry for entry in plan.baselines if entry.level == STATE_BASELINE_LEVEL
    ]
    artifacts: list[CacheManifestEntry] = []
    for entry in plan.datasets:
        stored = store.describe(entry.path)
        artifacts.append(
            ManifestArtifact(
                type="dataset",
                path=entry.path,
                filename=entry.filename,
                folder=entry.folder,
                year=entry.year,
                identity_digest=entry.digest,
                content_sha256=stored.content_sha256,
                size_bytes=stored.size_bytes,
            )
        )
    for entry in group_baselines:
        stored = store.describe(entry.path)
        artifacts.append(
            ManifestArtifact(
                type="baseline",
                path=entry.path,
                filename=entry.filename,
                folder=entry.folder,
                year=entry.year,
                identity_digest=entry.digest,
                content_sha256=stored.content_sha256,
                size_bytes=stored.size_bytes,
            )
        )
    for entry in plan.state_datasets:
        stored = store.describe(entry.path)
        artifacts.append(
            StateDatasetManifestArtifact(
                type="state_dataset",
                path=entry.path,
                filename=entry.filename,
                folder=entry.folder,
                state_code=entry.state_code,
                year=entry.year,
                identity_digest=entry.digest,
                content_sha256=stored.content_sha256,
                size_bytes=stored.size_bytes,
            )
        )
    for entry in state_baselines:
        stored = store.describe(entry.path)
        artifacts.append(
            StateBaselineManifestArtifact(
                type="state_baseline",
                path=entry.path,
                filename=entry.filename,
                folder=entry.folder,
                state_code=entry.state_code or "",
                region=entry.region_codes[0],
                year=entry.year,
                identity_digest=entry.digest,
                content_sha256=stored.content_sha256,
                size_bytes=stored.size_bytes,
            )
        )
    return CacheManifest(
        country=country,
        years=plan.years,
        partition_sha256=plan.partition_sha256,
        bundle=plan.bundle,
        artifacts=tuple(artifacts),
    )


def _plan_country(plan: PrecomputePlan) -> Literal["us", "uk"]:
    """Return the one cache country a plan's entries name; ``ValueError`` otherwise."""
    countries = {
        entry.country
        for entry in (*plan.datasets, *plan.baselines, *plan.state_datasets)
    }
    if len(countries) != 1 or not countries <= {"us", "uk"}:
        msg = f"A cache plan covers the US or the UK alone, not {sorted(countries)}"
        raise ValueError(msg)
    return cast("Literal['us', 'uk']", countries.pop())


def publish_manifest_impl(bucket: str, plan: PrecomputePlan) -> str:
    """Store the cache manifest and return its digest.

    Raises ``RuntimeError`` when the bucket holds no passing determinism
    record for the planned baselines.
    """
    store = PrebuiltCacheStore(bucket)
    # Checked here, not only by the caller, so no run can publish baselines
    # that never passed the determinism check.
    if not store.exists(determinism_record_path(plan.baselines)):
        msg = "Prebuilt cache baselines have not passed determinism"
        raise RuntimeError(msg)
    return store.write_manifest(build_manifest(plan, store).canonical_payload())


@dataclass(frozen=True)
class CachePrecomputeFunctions:
    """The seven Modal function handles the cache precompute orchestration calls."""

    plan_artifacts: modal.Function
    split_state_sources: modal.Function
    build_dataset: modal.Function
    build_state_datasets: modal.Function
    compute_baseline: modal.Function
    verify_determinism: modal.Function
    publish_manifest: modal.Function


def run_precompute(
    bucket: str,
    *,
    functions: CachePrecomputeFunctions,
    country: str = "us",
    echo: Callable[[str], None] = print,
) -> str:
    """Build ``country``'s missing cache files, check determinism, publish the manifest.

    Missing datasets are built first, then missing baselines, in parallel
    Modal calls. Missing state datasets are built alongside, one call per
    state and year, each from its state's own source file; for the US, the
    split that stores those files finishes before the first of these builds
    starts, and runs even when none is missing, since a worker reads the
    source files for the years the plan doesn't cover. A region group's
    baseline never waits for the state builds; a
    state's baseline is computed on its state year file, so state baselines
    start only once every state dataset build has finished. Without state
    baselines to compute, the state builds are waited for only before the
    manifest is published. Prints the manifest digest through ``echo`` and
    returns it. Exits with ``SystemExit`` when the determinism check fails.
    """
    plan = PrecomputePlan.model_validate(
        functions.plan_artifacts.remote(bucket, country)
    )
    work = select_work(plan)
    dataset_calls = [
        functions.build_dataset.spawn(bucket, entry.model_dump())
        for entry in work.datasets
    ]
    if country.lower() == "us":
        states = functions.split_state_sources.spawn(bucket).get()
        echo(f"State source files: {len(states)} written")
    # Each state's file is its own build; they are reported per year and
    # dataset.
    state_calls: dict[tuple[int, str], list[Any]] = {}
    for entry in work.state_datasets:
        state_calls.setdefault((entry.year, entry.dataset), []).append(
            functions.build_state_datasets.spawn(
                bucket, entry.year, [entry.model_dump()]
            )
        )
    for call in dataset_calls:
        DatasetBuildResult.model_validate(call.get())
    group_work = [
        entry for entry in work.baselines if entry.level != STATE_BASELINE_LEVEL
    ]
    state_work = [
        entry for entry in work.baselines if entry.level == STATE_BASELINE_LEVEL
    ]
    baseline_calls = [
        functions.compute_baseline.spawn(bucket, entry.model_dump())
        for entry in group_work
    ]
    if state_work:
        _report_state_builds(state_calls, echo)
        baseline_calls.extend(
            functions.compute_baseline.spawn(bucket, entry.model_dump())
            for entry in state_work
        )
    for call in baseline_calls:
        BaselineBuildResult.model_validate(call.get())
    # A run that computed baselines checks one of each planned level: the
    # first it computed of that level, else the level's first planned one,
    # so the new determinism record covers every level. A run that computed
    # none still checks each level's first planned one when no earlier run
    # recorded a pass, so a plan is never published unchecked. That may not
    # be the baseline a failed earlier run checked: the store keeps no
    # record of which one failed.
    if work.baselines or not plan.determinism_verified:
        probes = _determinism_probes(work.baselines, plan.baselines)
        verdict = DeterminismVerdict.model_validate(
            functions.verify_determinism.remote(
                bucket,
                plan.model_dump(),
                [probe.model_dump() for probe in probes],
            )
        )
        if not verdict.equal:
            raise SystemExit(
                "Prebuilt cache determinism validation failed: "
                + "; ".join(verdict.differences)
            )
    if not state_work:
        _report_state_builds(state_calls, echo)
    digest = functions.publish_manifest.remote(bucket, plan.model_dump())
    if not isinstance(digest, str) or not digest:
        msg = "Prebuilt cache manifest publisher returned no digest"
        raise RuntimeError(msg)
    echo(manifest_digest_line(digest))
    return digest


def _determinism_probes(
    computed: Sequence[BaselinePlanEntry],
    planned: Sequence[BaselinePlanEntry],
) -> list[BaselinePlanEntry]:
    """Return one baseline of each planned level, in plan order.

    Each level's first ``computed`` baseline, or its first ``planned`` one
    when this run computed none of that level.
    """
    first_computed: dict[str, BaselinePlanEntry] = {}
    for entry in computed:
        first_computed.setdefault(entry.level, entry)
    first_planned: dict[str, BaselinePlanEntry] = {}
    for entry in planned:
        first_planned.setdefault(entry.level, entry)
    return [first_computed.get(level, entry) for level, entry in first_planned.items()]


def _report_state_builds(
    state_calls: Mapping[tuple[int, str], Sequence[Any]], echo: Callable[[str], None]
) -> None:
    """Wait for every state dataset build; print what each year and dataset uploaded."""
    for (year, dataset), calls in state_calls.items():
        results = [
            StateDatasetBuildResult.model_validate(result)
            for call in calls
            for result in call.get()
        ]
        uploaded = [result for result in results if result.uploaded]
        echo(
            f"State datasets {year} {dataset}: {len(results)} built, "
            f"{len(uploaded)} uploaded "
            f"({sum(result.size_bytes for result in uploaded)} bytes) in "
            f"{max((result.build_seconds for result in results), default=0.0)} s"
        )
