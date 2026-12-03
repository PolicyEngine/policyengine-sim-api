"""Stop keeping household containers running in replaced v2 apps.

Placeholder: nothing is lowered yet.
"""

from __future__ import annotations

import modal

HOUSEHOLD_FUNCTION_NAMES: tuple[str, ...] = ()


class HouseholdContainerLoweringError(RuntimeError):
    """The manifest or the application list could not be read."""


def list_applications(environment: str, *, run: object = None) -> str:
    """Return no applications yet."""
    del environment, run
    return ""


def modal_function(
    application_name: str, function_name: str, environment: str
) -> object:
    """Look up nothing yet."""
    del application_name, function_name, environment


def open_manifest(manifest_name: str, environment: str) -> object:
    """Open nothing yet."""
    del manifest_name, environment


def lower_replaced_household_containers(**kwargs: object) -> int:
    """Lower nothing yet."""
    del kwargs
    return 0


def main(argv: list[str] | None = None, **kwargs: object) -> int:
    """Lower nothing yet."""
    del argv, kwargs
    return 0


__all__ = ["modal"]
