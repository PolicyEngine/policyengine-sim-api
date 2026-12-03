"""How many containers each v2 household function keeps running.

Placeholder: the deploy's settings are not read yet.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping

MIN_CONTAINERS_VARIABLE = "HOUSEHOLD_FUNCTION_MIN_CONTAINERS"
SCALEDOWN_WINDOW_VARIABLE = "HOUSEHOLD_FUNCTION_SCALEDOWN_WINDOW_SECONDS"


def household_function_scaling(
    environ: Mapping[str, str], *, max_containers: int
) -> dict[str, int]:
    """Return no settings yet."""
    del environ, max_containers
    return {}
