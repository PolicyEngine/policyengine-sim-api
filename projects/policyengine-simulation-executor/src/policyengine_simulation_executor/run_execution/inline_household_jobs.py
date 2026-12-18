"""Delete the finished inline household jobs of versions a deploy replaced.

A household job of a household given in the request names no stored
household. API v1's household calculations run on the .py version API v1 is
deployed with, which, after a newer version deploys, is normally the one before
the v2 version manifest's default until API v1 is upgraded. So once a deploy has
moved that default, it keeps the finished inline jobs calculated with those two
versions and deletes the rest, which includes API v1's when it is on neither
(the executor's README says when). Each deploy calls
``delete_inline_household_jobs_of_replaced_versions`` once the default is
verified: it reads the manifest's default worker and the one before it
(``version_before_default``), takes the versions each of their household
functions calculates with, and deletes every inline job on other versions that
finished more than ``INLINE_JOB_MINIMUM_AGE`` ago (``InlineHouseholdJobStore``):
a country neither has a household function for keeps none of its inline jobs
that finished that long ago. When the default has no household function at all,
nothing is deleted, so an unexpected manifest never empties the table.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Protocol

from policyengine_simulation_contract.worker_manifest import (
    read_v2_manifest,
    version_before_default,
)
from policyengine_simulation_persistence.worker_stores import DeployedHouseholdVersions

if TYPE_CHECKING:
    from collections.abc import Mapping

    from policyengine_simulation_contract.worker_manifest import (
        V2ManifestStore,
        V2VersionManifest,
        V2WorkerVersion,
    )


# How long a finished inline job is kept before a deploy may delete it: as
# long as D3 · 5's submit-and-poll helper waits for a calculation, so a caller
# still reading a job that just finished finds its result rather than a 404.
INLINE_JOB_MINIMUM_AGE = timedelta(minutes=10)


class InlineHouseholdJobRemover(Protocol):
    """Deletes finished inline jobs of other versions (``InlineHouseholdJobStore``)."""

    def delete_finished_inline_jobs_of_other_versions(
        self,
        deployed_versions: Mapping[str, tuple[DeployedHouseholdVersions, ...]],
        *,
        completed_before: datetime,
    ) -> int:
        """Delete each inline job finished before a time, not on its versions; count."""
        ...


def deployed_household_versions(
    manifest: V2VersionManifest,
) -> dict[str, tuple[DeployedHouseholdVersions, ...]]:
    """Return the versions of each household function whose jobs a deploy keeps.

    Each country the default worker, or the worker of the version before it,
    has a household function for maps to the versions the simulation service
    records on a household job each runs: the country package's and .py's, the
    default's first. Return nothing when the default has no household
    function.
    """
    of_default = _household_versions(manifest.versions[manifest.default_version])
    if not of_default:
        return {}
    version_before = version_before_default(manifest)
    of_version_before = (
        {}
        if version_before is None
        else _household_versions(manifest.versions[version_before])
    )
    return {
        country: tuple(
            versions[country]
            for versions in (of_default, of_version_before)
            if country in versions
        )
        for country in {**of_default, **of_version_before}
    }


def _household_versions(
    worker: V2WorkerVersion,
) -> dict[str, DeployedHouseholdVersions]:
    """Return the versions of each household function ``worker`` deploys."""
    bundle = worker.bundle
    return {
        country_bundle.country: DeployedHouseholdVersions(
            country_package_version=country_bundle.country_package_version,
            policyengine_version=bundle.policyengine_version,
        )
        for country_bundle in bundle.countries
        if worker.household_worker(country_bundle.country) is not None
    }


def delete_inline_household_jobs_of_replaced_versions(
    store: InlineHouseholdJobRemover,
    manifest_store: V2ManifestStore,
    *,
    now: datetime | None = None,
) -> int:
    """Delete the inline jobs on replaced versions, once old enough.

    The default's versions and those of the version before it are kept. Only
    jobs that finished more than ``INLINE_JOB_MINIMUM_AGE`` before ``now``
    (the current time when omitted) go. Return how many were deleted:
    none when the default worker has no household function, since no job can
    then be compared with one. Raise LookupError when no manifest has been
    published, rather than guess which versions are deployed.
    """
    manifest = read_v2_manifest(manifest_store)
    if manifest is None:
        msg = "the v2 version manifest has not been published"
        raise LookupError(msg)
    deployed_versions = deployed_household_versions(manifest)
    if not deployed_versions:
        return 0
    cutoff = (now or datetime.now(UTC)) - INLINE_JOB_MINIMUM_AGE
    return store.delete_finished_inline_jobs_of_other_versions(
        deployed_versions, completed_before=cutoff
    )
