"""Strict models crossing API v2 precompute function boundaries."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .partition import MAX_SEGMENT_COUNT

# The plan's baseline levels: the 20 groups of states a segmented nationwide
# US run splits into, single states on their state year files, and the UK-wide
# run on the default (national) and on the dense local-area dataset's year file,
# and the parts a UK-wide run on either of those year files splits into.
GROUP_BASELINE_LEVEL = "state_group"
PART_BASELINE_LEVEL = "region_group"
STATE_BASELINE_LEVEL = "state"
WHOLE_DATASET_BASELINE_LEVELS = frozenset({"national", "local_area"})


class StrictCacheModel(BaseModel):
    """Base for the cache models: unknown fields are rejected and values are frozen."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class CacheBundleIdentity(StrictCacheModel):
    """The installed bundle's versions and default dataset, for the cache's country."""

    bundle_manifest_sha256: str
    policyengine_version: str
    core_package_version: str
    country_package_version: str
    data_package_version: str
    data_artifact_revision: str
    default_dataset: str


class DatasetPlanEntry(StrictCacheModel):
    """One planned dataset year, its cache path and whether it is already stored.

    ``folder`` is the handler's prebuilt folder for the year file, where the
    worker image places it, relative to its data folder.
    """

    country: str
    year: int
    digest: str
    path: str
    filename: str
    folder: str
    exists: bool


class StateDatasetPlanEntry(StrictCacheModel):
    """One state's planned year file, filtered from a regional dataset.

    ``folder`` is the handler's prebuilt folder for the state, where the
    worker image places the file, relative to its data folder; every state's
    file has the same ``filename``. ``exists`` records whether the bucket
    already holds it.
    """

    country: str
    year: int
    state_code: str
    region: str
    dataset: str
    digest: str
    path: str
    filename: str
    folder: str
    exists: bool


class BaselinePlanEntry(StrictCacheModel):
    """One planned baseline for a year and a region group, state or whole dataset.

    ``level`` is ``state_group`` for a group of states, with its
    ``segment_index`` in the national partition and no ``state_code``;
    ``state`` for a single state, whose only region code is that state's,
    with its ``state_code`` and no ``segment_index``; or ``national`` or
    ``local_area`` for a run of a whole dataset's year file (the UK-wide
    run), whose only region code is the country's, with neither; or
    ``region_group`` for a part of a UK-wide run, on one of those year files,
    with its ``segment_index`` among its dataset's parts and no
    ``state_code``.
    ``filename`` is the name .py saves and loads, beside the year file it is
    computed on, so ``folder`` is that year file's prebuilt folder: the
    national one for a group, the state's own for a state, and for a whole
    dataset its own, which also names the dataset. ``exists`` records whether
    the bucket already holds the file.
    """

    country: str
    year: int
    level: Literal["state_group", "state", "national", "local_area", "region_group"] = (
        GROUP_BASELINE_LEVEL
    )
    segment_index: Annotated[int, Field(ge=0, lt=MAX_SEGMENT_COUNT)] | None = None
    region_codes: Annotated[tuple[str, ...], Field(min_length=1)]
    state_code: str | None = None
    digest: str
    path: str
    filename: str
    folder: str
    simulation_id: str
    output_plan_sha256: str
    exists: bool

    @model_validator(mode="after")
    def _fields_match_the_level(self) -> BaselinePlanEntry:
        if self.level in {GROUP_BASELINE_LEVEL, PART_BASELINE_LEVEL}:
            if self.segment_index is None or self.state_code is not None:
                msg = "a group baseline has a segment index and no state code"
                raise ValueError(msg)
        elif self.level in WHOLE_DATASET_BASELINE_LEVELS:
            if (
                self.segment_index is not None
                or self.state_code is not None
                or len(self.region_codes) != 1
            ):
                msg = (
                    "a whole-dataset baseline has one region code, no segment "
                    "index and no state code"
                )
                raise ValueError(msg)
        elif (
            self.segment_index is not None
            or not self.state_code
            or len(self.region_codes) != 1
        ):
            msg = (
                "a state baseline has a state code, one region code and no "
                "segment index"
            )
            raise ValueError(msg)
        return self


class PrecomputePlan(StrictCacheModel):
    """Every dataset and baseline the cache holds for the installed bundle.

    ``determinism_verified`` is true when the bucket holds a passing
    determinism record for exactly these baselines.
    """

    schema_version: Literal[1] = 1
    years: tuple[int, ...]
    datasets: tuple[DatasetPlanEntry, ...]
    baselines: tuple[BaselinePlanEntry, ...]
    bundle: CacheBundleIdentity
    partition_sha256: str
    determinism_verified: bool
    state_datasets: tuple[StateDatasetPlanEntry, ...] = ()


class WorkSelection(StrictCacheModel):
    """The planned datasets, state datasets and baselines a run still has to build."""

    datasets: tuple[DatasetPlanEntry, ...]
    baselines: tuple[BaselinePlanEntry, ...]
    state_datasets: tuple[StateDatasetPlanEntry, ...] = ()


class CacheObject(StrictCacheModel):
    """A stored cache object's path, content digest and size."""

    path: str
    content_sha256: str
    size_bytes: Annotated[int, Field(ge=0)]


class DatasetBuildResult(CacheObject):
    """A built dataset file and whether this run uploaded it."""

    year: int
    uploaded: bool
    build_seconds: float


class StateDatasetBuildResult(CacheObject):
    """A built state dataset file and whether this run uploaded it.

    ``build_seconds`` is how long the year's build had run when this file was
    uploaded, so the last result of a build gives its whole duration.
    """

    year: int
    state_code: str
    uploaded: bool
    build_seconds: float


class BaselineBuildResult(CacheObject):
    """A computed baseline file and whether this run uploaded it.

    ``segment_index`` is a group baseline's, and None for any other.
    """

    year: int
    segment_index: int | None = None
    simulation_id: str
    cache_outcome: Literal["hit", "incomplete", "miss"] | None
    uploaded: bool
    compute_seconds: float


class DeterminismVerdict(StrictCacheModel):
    """Whether a stored baseline matched a fresh calculation.

    ``differences`` lists at most the first 50 differing entities or columns.
    """

    equal: bool
    differences: tuple[str, ...]


class ManifestArtifact(StrictCacheModel):
    """One dataset or baseline file listed in the cache manifest.

    The worker image places it in ``folder``, relative to its data folder.
    """

    type: Literal["dataset", "baseline"]
    path: str
    filename: str
    folder: str
    year: int
    identity_digest: str
    content_sha256: str
    size_bytes: int


class StateDatasetManifestArtifact(StrictCacheModel):
    """One state's year file, which the worker image places in its state ``folder``.

    Its own model, so dataset and baseline entries keep their exact wire shape.
    """

    type: Literal["state_dataset"]
    path: str
    filename: str
    folder: str
    state_code: str
    year: int
    identity_digest: str
    content_sha256: str
    size_bytes: int


class StateBaselineManifestArtifact(StrictCacheModel):
    """One state's current-law baseline, placed beside its state year file.

    Its own type, so ``baseline`` entries stay the region groups' baselines:
    the cache release a deployed worker reports counts only those.
    """

    type: Literal["state_baseline"]
    path: str
    filename: str
    folder: str
    state_code: str
    region: str
    year: int
    identity_digest: str
    content_sha256: str
    size_bytes: int


CacheManifestEntry = Annotated[
    ManifestArtifact | StateDatasetManifestArtifact | StateBaselineManifestArtifact,
    Field(discriminator="type"),
]


class CacheManifest(StrictCacheModel):
    """The published list of one country's cache files for one bundle.

    Each country's manifest is published, and its digest carried to the
    images, on its own (``store.cache_manifest_digest_env_name``).
    ``partition_sha256`` digests the parts a national run is split into: the
    US region groups, or the UK's planned parts (the UK-wide dataset's, then
    the local-area dataset's); a country without parts has the digest of an
    empty list.
    """

    manifest_schema: Literal["manifest-1"] = Field(
        default="manifest-1",
        alias="schema",
        serialization_alias="schema",
    )
    country: Literal["us", "uk"] = "us"
    years: tuple[int, ...]
    partition_sha256: str
    bundle: CacheBundleIdentity
    artifacts: tuple[CacheManifestEntry, ...]

    def canonical_payload(self) -> dict[str, Any]:
        """Return the JSON payload that is hashed and stored, keyed by ``schema``."""
        return self.model_dump(mode="json", by_alias=True)
