"""The versions a request names, and the deployed worker that runs it.

API v1 and API v2 requests both run on the .py version API v1 is deployed
with. So a request can name a .py version, and the version of the country
package that release installs, and API v1 names those it installs. The
service runs that version's worker in the v2 version manifest, which keeps
every deployed version. It refuses a version with no worker
(``unknown_policyengine_version``) and a country package version the named
.py release doesn't install (``country_package_version_mismatch``), and never
runs another version in its place. Deploying a newer .py version, which moves
the manifest's default, therefore changes nothing for API v1's requests: they
move to it when API v1 is upgraded. This is how the gateway resolves the same
two versions on API v1's own jobs.

A request naming no .py version runs on the manifest's default, as a gateway
request naming none runs on the latest. They differ for a country package
version named alone: the gateway runs the application that has it, and this
service refuses it unless the default installs it. API v1 names both.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

if TYPE_CHECKING:
    from policyengine_simulation_contract.stage12_manifest import (
        V2VersionManifest,
        V2WorkerVersion,
    )

PackageVersion = Annotated[str, Field(min_length=1, max_length=255)]
# Why the versions a request names are refused (400).
RequestedVersionsRefusalCode = Literal[
    # The v2 version manifest has no worker for the named .py version.
    "unknown_policyengine_version",
    # The named country package version isn't the one the .py version installs.
    "country_package_version_mismatch",
]
# The request fields that name them: a stored row keeps the versions its
# calculation ran on in columns of its own, not among the request's options.
REQUESTED_VERSION_FIELDS = frozenset(
    {"policyengine_version", "country_package_version"}
)
# What the routes' descriptions say of them.
REQUESTED_WORKER = (
    "the v2 worker of the .py version the request names, or the v2 version "
    "manifest's default worker when it names none"
)
REQUESTED_VERSIONS_REFUSED = (
    "or no v2 worker has the versions the request names "
    "(unknown_policyengine_version, country_package_version_mismatch)"
)


@dataclass(frozen=True)
class RequestedVersions:
    """The .py and country package versions a request names, each None for none."""

    policyengine_version: str | None
    country_package_version: str | None


class VersionedRequest(BaseModel):
    """A request body that may name the versions its calculation runs on."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    policyengine_version: PackageVersion | None = Field(
        default=None,
        description=(
            "The .py version whose deployed worker runs the request. A version "
            "with no worker is refused (400 unknown_policyengine_version), "
            "never replaced by another. Without it, the default worker runs it."
        ),
    )
    country_package_version: PackageVersion | None = Field(
        default=None,
        description=(
            "The country package version that .py version installs. Another is "
            "refused (400 country_package_version_mismatch)."
        ),
    )

    @property
    def requested_versions(self) -> RequestedVersions:
        """Return the versions the request names."""
        return RequestedVersions(
            policyengine_version=self.policyengine_version,
            country_package_version=self.country_package_version,
        )


class RequestedVersionsRefusedError(LookupError):
    """No deployed worker has the versions a request names; ``code`` says why."""

    def __init__(self, detail: str, *, code: RequestedVersionsRefusalCode) -> None:
        """Keep the code the route answers with; the detail is the message."""
        super().__init__(detail)
        self.code: RequestedVersionsRefusalCode = code


def requested_worker(
    manifest: V2VersionManifest, country: str, requested: RequestedVersions
) -> V2WorkerVersion:
    """Return the worker of the .py version ``requested`` names, or the default.

    Raise RequestedVersionsRefusedError when the manifest has no worker for
    it, or the worker's bundle holds another version of ``country``'s package
    than the one named.
    """
    version = requested.policyengine_version
    if version is None:
        version = manifest.default_version
    worker = manifest.versions.get(version)
    if worker is None:
        msg = f"No v2 worker is deployed for .py {version}."
        raise RequestedVersionsRefusedError(msg, code="unknown_policyengine_version")
    named = requested.country_package_version
    installed = next(
        (
            bundle.country_package_version
            for bundle in worker.bundle.countries
            if bundle.country == country
        ),
        None,
    )
    # A country the worker doesn't run is refused by the caller, which looks
    # up the country's function next.
    if named is not None and installed is not None and named != installed:
        msg = (
            f".py {version} installs {country} package version {installed}, "
            f"not {named}."
        )
        raise RequestedVersionsRefusedError(
            msg, code="country_package_version_mismatch"
        )
    return worker
