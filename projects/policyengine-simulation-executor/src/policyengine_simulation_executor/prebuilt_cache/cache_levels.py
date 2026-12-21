"""Which year files and baselines the v2 report app's cache builds, per country.

The level handlers (``levels``) say what each country and dataset level
builds; these settings say which of those levels the v2 cache covers. They
are the cache's own, separate from the run_simulation app's
``CountryPrebuilt.year_file_levels`` and ``baseline_levels``, so a task that
adds files or fixed baseline IDs to the run_simulation app does not add them
to the v2 cache by itself.

``CACHE_BASELINE_LEVELS`` also decides which runs get a fixed cache ID at run
time (``run_execution.cached_simulation.qualifying_cache_identity``): only a
run whose level the cache precomputes baselines for. For the US that is the
20 groups of states a nationwide report splits into, then each single state
on its own state year file (the state-level dataset). The group level stays
first: the v2 snapshot warm-up calculates the first level's first target,
which must be a region group. For the UK it is the UK-wide run on each of its
two whole-dataset year files: the default (national) dataset's, and the
dense dataset's that the release routes constituencies and local authorities
to, which a UK-wide local-area report reads; then each part a UK-wide run is
calculated in, on the year file of each dataset with parts (today the default
one). Groups of nations
get a fixed ID from the part level without a precomputed file; the four
nations, one-nation local-area runs and reforms get none.

Every function reads the settings when called, so tests can replace them.
"""

from __future__ import annotations

from policyengine_simulation_executor.prebuilt_cache.levels import DatasetLevel

# The year-file levels the cache builds and the image holds, per country.
CACHE_YEAR_FILE_LEVELS: dict[str, tuple[DatasetLevel, ...]] = {
    "us": (DatasetLevel.NATIONAL, DatasetLevel.STATE),
    "uk": (DatasetLevel.NATIONAL, DatasetLevel.LOCAL_AREA),
}
# The levels whose year files and baselines cover a whole dataset (the UK's):
# the precompute plans their baselines, and the worker keys their runs, by
# this one set.
WHOLE_DATASET_LEVELS = (DatasetLevel.NATIONAL, DatasetLevel.LOCAL_AREA)

# The levels whose runs read a whole-dataset year file and are keyed on it,
# with their region codes and their scope: the whole-dataset levels, and the
# UK's parts, each a group of regions on one of those year files.
DATASET_KEYED_LEVELS = (*WHOLE_DATASET_LEVELS, DatasetLevel.REGION_GROUP)
# The levels whose current-law baselines the cache precomputes, per country.
CACHE_BASELINE_LEVELS: dict[str, tuple[DatasetLevel, ...]] = {
    "us": (DatasetLevel.STATE_GROUP, DatasetLevel.STATE),
    "uk": (DatasetLevel.NATIONAL, DatasetLevel.LOCAL_AREA, DatasetLevel.REGION_GROUP),
}


def cache_year_file_levels(country: str) -> tuple[DatasetLevel, ...]:
    """Return the year-file levels the cache builds for ``country``, if any."""
    return CACHE_YEAR_FILE_LEVELS.get(country.lower(), ())


def cache_baseline_levels(country: str) -> tuple[DatasetLevel, ...]:
    """Return the levels whose baselines the cache precomputes for ``country``."""
    return CACHE_BASELINE_LEVELS.get(country.lower(), ())
