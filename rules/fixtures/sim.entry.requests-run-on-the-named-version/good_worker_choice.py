"""Proof fixture: a worker choice the rule accepts.

It runs the version the request names, refuses one with no worker, and runs the
default only when the request names none.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from policyengine_simulation_entry.requested_versions import (
    RequestedVersionsRefusedError,
)

if TYPE_CHECKING:
    from policyengine_simulation_contract.stage12_manifest import (
        V2VersionManifest,
        V2WorkerVersion,
    )
    from policyengine_simulation_entry.requested_versions import RequestedVersions


def the_named_version(
    manifest: V2VersionManifest, _country: str, requested: RequestedVersions
) -> V2WorkerVersion:
    """Return the named version's worker; raise when there is none."""
    version = requested.policyengine_version or manifest.default_version
    worker = manifest.versions.get(version)
    if worker is None:
        msg = f"no v2 worker for {version}"
        raise RequestedVersionsRefusedError(msg, code="unknown_policyengine_version")
    return worker
