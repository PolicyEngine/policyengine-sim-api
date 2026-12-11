"""How many containers each v2 household class keeps running.

The deploy passes its environment's values to ``modal deploy`` of
``src/modal/v2_app.py`` as two environment variables, from the reusable
deploy workflow's ``household_function_min_containers`` and
``household_function_scaledown_window_seconds`` inputs: production keeps one
container per country running, so a calculation after idle doesn't wait for
one to start, and stops extra containers after ten idle minutes; staging
keeps none, with Modal's 60 seconds. The app gives both household classes
(``HouseholdWorkerUS``, ``HouseholdWorkerUK``) these settings when it is
deployed; its plain household functions, kept for callers deployed before
the classes, keep no container.

Without the variables, as inside a Modal container or in a deploy that sets
neither, the classes keep no container and use Modal's idle window. An
invalid value raises ValueError, so the deploy stops.

Every .py version's v2 app stays deployed, so once the v2 default has moved,
``src/modal/utils/lower_replaced_household_containers.py`` sets the default's
household classes to the environment's minimum again and every other app's
household classes and functions to 0.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, NotRequired, TypedDict

if TYPE_CHECKING:
    from collections.abc import Mapping

MIN_CONTAINERS_VARIABLE = "HOUSEHOLD_FUNCTION_MIN_CONTAINERS"
SCALEDOWN_WINDOW_VARIABLE = "HOUSEHOLD_FUNCTION_SCALEDOWN_WINDOW_SECONDS"
# The idle windows Modal accepts, in seconds.
SCALEDOWN_WINDOW_RANGE = (2, 3600)
_WHOLE_NUMBER = re.compile(r"[0-9]+")


class HouseholdFunctionScaling(TypedDict):
    """The keyword arguments the household classes' declarations add."""

    min_containers: int
    scaledown_window: NotRequired[int]


def _whole_number(variable: str, value: str) -> int:
    """Return ``value`` as a whole number, or raise ValueError naming ``variable``."""
    # Only ASCII digits: int() would also accept signs, spaces, underscores
    # and other scripts' digits.
    if not _WHOLE_NUMBER.fullmatch(value):
        msg = f"{variable} must be a whole number of 0 or more, not {value!r}"
        raise ValueError(msg)
    return int(value)


def household_function_scaling(
    environ: Mapping[str, str], *, max_containers: int
) -> HouseholdFunctionScaling:
    """Return the household classes' Modal autoscaler settings from ``environ``.

    ``min_containers`` is always present, 0 when its variable is unset or
    empty; ``scaledown_window`` only when its variable is set. Raises
    ValueError for a minimum that is not a whole number from 0 to
    ``max_containers``, or an idle window outside Modal's 2 to 3600 seconds.
    """
    settings: HouseholdFunctionScaling = {"min_containers": 0}
    minimum = environ.get(MIN_CONTAINERS_VARIABLE, "")
    if minimum:
        settings["min_containers"] = _whole_number(MIN_CONTAINERS_VARIABLE, minimum)
        if settings["min_containers"] > max_containers:
            msg = (
                f"{MIN_CONTAINERS_VARIABLE} must be at most {max_containers}, "
                "the household classes' container limit"
            )
            raise ValueError(msg)
    window = environ.get(SCALEDOWN_WINDOW_VARIABLE, "")
    if window:
        seconds = _whole_number(SCALEDOWN_WINDOW_VARIABLE, window)
        shortest, longest = SCALEDOWN_WINDOW_RANGE
        if not shortest <= seconds <= longest:
            msg = (
                f"{SCALEDOWN_WINDOW_VARIABLE} must be from {shortest} to "
                f"{longest} seconds, not {seconds}"
            )
            raise ValueError(msg)
        settings["scaledown_window"] = seconds
    return settings
