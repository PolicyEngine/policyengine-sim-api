"""Deployment assertions for normalized installed bundle values."""

from __future__ import annotations

from typing import TYPE_CHECKING

from .errors import InstalledBundleError

if TYPE_CHECKING:
    from collections.abc import Mapping

    from policyengine_simulation_contract.installed_bundle import BundleManifest


def assertion_values(bundle: BundleManifest) -> dict[str, str]:
    """Flatten the bundle's assertable versions under dotted names.

    Per-country fields are named ``countries.<country>.<field>``.
    """
    values = {
        "policyengine_version": bundle.policyengine_version,
        "policyengine_requirement": bundle.policyengine_requirement,
        "core_package_version": bundle.core_package_version,
        "core_package_requirement": bundle.core_package_requirement,
    }
    for country in bundle.countries:
        prefix = f"countries.{country.country}"
        values.update(
            {
                f"{prefix}.country_package_name": country.country_package_name,
                f"{prefix}.country_package_version": country.country_package_version,
                f"{prefix}.data_package_name": country.data_package_name,
                f"{prefix}.data_package_version": country.data_package_version,
                f"{prefix}.data_release_version": country.data_release_version,
                f"{prefix}.default_dataset": country.default_dataset,
                f"{prefix}.default_dataset_uri": country.default_dataset_uri,
                f"{prefix}.data_artifact_revision": country.data_artifact_revision,
            }
        )
    return values


def assert_expected_bundle_values(
    bundle: BundleManifest,
    expected: Mapping[str, str],
) -> None:
    """Check external values without allowing them to select bundle content."""
    actual = assertion_values(bundle)
    for name, expected_value in expected.items():
        if name not in actual:
            msg = f"Unknown installed bundle assertion {name!r}"
            raise InstalledBundleError(msg)
        if actual[name] != expected_value:
            msg = (
                f"Installed bundle assertion {name!r} does not match "
                "the packaged bundle"
            )
            raise InstalledBundleError(msg)
