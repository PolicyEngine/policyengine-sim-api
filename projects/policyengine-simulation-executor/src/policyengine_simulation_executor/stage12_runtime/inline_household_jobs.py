"""Delete the finished inline household jobs of versions a deploy replaced.

A household job of a household given in the request names no stored
household. The simulation service runs every household calculation on the
v2 version manifest's default worker, so once a deploy has moved that
default, a finished inline job calculated with other versions is no longer
needed. Each deploy calls ``delete_inline_household_jobs_of_replaced_versions``
once the default is verified: it reads the manifest's default worker, takes
the versions each of its household functions calculates with, and deletes
every inline job on other versions that finished more than
``INLINE_JOB_MINIMUM_AGE`` ago (``InlineHouseholdJobStore``): a country the
default has no household function for keeps none of its inline jobs that
finished that long ago. When the default has no household function at all,
nothing is deleted, so an unexpected manifest never empties the table.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Protocol

from policyengine_simulation_contract.stage12_manifest import read_v2_manifest
from policyengine_stage12_persistence import DeployedHouseholdVersions

if TYPE_CHECKING:
    from collections.abc import Mapping

    from policyengine_simulation_contract.stage12_manifest import (
        V2ManifestStore,
        V2VersionManifest,
    )


# How long a finished inline job is kept before a deploy may delete it: as
# long as D3 · 5's submit-and-poll helper waits for a calculation, so a caller
# still reading a job that just finished finds its result rather than a 404.
INLINE_JOB_MINIMUM_AGE = timedelta(minutes=10)


class InlineHouseholdJobRemover(Protocol):
    """Deletes finished inline jobs of other versions (``InlineHouseholdJobStore``)."""

    def delete_finished_inline_jobs_of_other_versions(
        self,
        deployed_versions: Mapping[str, DeployedHouseholdVersions],
        *,
        completed_before: datetime,
    ) -> int:
        """Delete each inline job finished before a time, not on its versions; count."""
        ...


def deployed_household_versions(
    manifest: V2VersionManifest,
) -> dict[str, DeployedHouseholdVersions]:
    """Return the versions of each household function the default worker deploys.

    Each country the default worker has a household function for maps to its
    country package's version and .py's, the versions the simulation service
    records on a household job it runs there.
    """
    worker = manifest.versions[manifest.default_version]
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
    """Delete the inline jobs not on the default worker's versions, once old enough.

    Only jobs that finished more than ``INLINE_JOB_MINIMUM_AGE`` before
    ``now`` (the current time when omitted) go. Return how many were deleted:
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
