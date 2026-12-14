"""Proof fixture: worker choices that run a request on a version it didn't name.

The rule must reject both. The first is a real past mistake: until this rule,
the Simulation Entrypoint ran every API v2 request on the v2 version manifest's
default worker, so deploying a newer .py version moved API v1's requests to it
before API v1 was upgraded. The second replaces a version with no worker by
the default instead of refusing it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from policyengine_simulation_contract.stage12_manifest import (
        V2VersionManifest,
        V2WorkerVersion,
    )
    from policyengine_simulation_entry.requested_versions import RequestedVersions


def always_the_default(
    manifest: V2VersionManifest, _country: str, _requested: RequestedVersions
) -> V2WorkerVersion:
    """Return the default worker, whatever version the request names."""
    return manifest.versions[manifest.default_version]


def the_default_when_unknown(
    manifest: V2VersionManifest, _country: str, requested: RequestedVersions
) -> V2WorkerVersion:
    """Return the named version's worker, or the default when it has none."""
    version = requested.policyengine_version or manifest.default_version
    return manifest.versions.get(version, manifest.versions[manifest.default_version])
