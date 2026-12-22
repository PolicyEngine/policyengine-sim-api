"""Run one calculation before Modal takes the v2 workers' memory snapshot.

A process's first calculation for a year does work that its later
calculations for that year reuse: mostly building the US parameter values at
the calculation date and the SPM threshold amounts, about 20 s of the first
calculation when profiled on Modal ``testing`` (2026-11-25, in the
run_simulation app). A later request can reuse only what the packages keep
for the whole process, such as the module-level parameter tree that every
simulation's baseline branch shares (``share_spm_policy`` in policyengine-us),
spm-calculator's threshold tables and the modules the calculation imports; a
request's reform builds its own parameter tree. The v2 workers' snapshot hook
otherwise only loads the models. So every v2 simulation worker class in
``src/modal/v2_app.py`` runs :func:`warm_up_first_calculation` in its
``@modal.enter(snap=True)`` hook, after the preload, and every container
restored from the snapshot starts with that work done for the warm-up year.
The run_simulation app's workers run the same kind of warm-up, which made
restored containers' first calculation 11 to 16 s faster on Modal
``testing``, with identical results; this one hasn't been measured.

A US worker's warm-up calculates one segment as a segmented national run's
child receives it: the reform side of the first region group whose
current-law baseline the v2 cache precomputes, for the first precompute
year, under a small reform. A v2 segment calculates one simulation, so a
reform segment always calculates, and never loads or computes the
precomputed current-law baseline, whatever the cache holds. (Its own
calculation still reads current-law values through its baseline branch,
which is what builds the module-level parameter values a later call reuses.)
The UK worker's warm-up calculates one simulation as a nation's report run
sends it: Northern Ireland's reform for the first precompute year, under a
small income tax reform, on the default dataset's year file the UK image
holds; a nation's run is the smallest calculation that loads that file, and
gets no cached baseline. Each runs only where it is safe before a snapshot,
and only where Modal takes one:

- **Only in a worker container Modal snapshots.** Modal runs the hook in
  every container that isn't restored, and takes a snapshot only where its
  worker set ``MODAL_ENABLE_SNAP_RESTORE`` to ``1``. Elsewhere the warm-up
  would delay the container's first call by about as long as a calculation.
- **No connection and no Secret.** It runs only when the country's models
  were preloaded, since importing them here would repeat the preload's work
  before the snapshot, and when the image's prebuilt folder holds the
  simulation's year file in a form .py reuses, looked up as a run looks it
  up, so nothing is downloaded or built from source. The calculation runs
  inside ``skip_gcp_credential_setup``, so the v2 calculation's Google
  Cloud credential setup reads no Modal Secret and writes no credentials
  file.
  (The preload before it already reads the Hugging Face token and fetches
  the data release manifest, as ``country_model_preload`` says. If the
  preload couldn't certify the US data, the prebuilt-folder lookup
  certifies it, with one more manifest request that closes when it
  returns.)
- **No telemetry.** It configures no observability and calculates with no
  runtime, so it writes no operation record or span, and the container's
  first call is still number 1 (``ContainerCalls`` in
  ``src/modal/container_calls.py``).
- **Nothing left for a request.** It removes the simulation it added to
  .py's in-process cache and the output file it saved in the prebuilt
  folder, and the memory warnings .py's cache marked as given
  (``_removing_what_the_calculation_leaves``), so a later call finds the
  image's files as it would without the warm-up. It then collects garbage,
  also after a failure. What stays is what the packages keep for the whole
  process.
- **Never fatal.** A failure or skip logs a warning, and the container
  starts as it would without the warm-up. The executor modules it uses are
  looked up when it runs, not when ``v2_app.py`` imports this module, so a
  move or rename in them costs only the warm-up.

The run_simulation app's warm-up (``src/modal/snapshot_warm_up.py``) does the
same for that app's workers. This module shares no code with it, since that
app is to be removed while this one stays.
"""

from __future__ import annotations

import contextlib
import gc
import logging
import os
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING

from src.modal.country_model_preload import COUNTRY_MODEL_MODULES

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator

    from policyengine_simulation_contract.run_contracts import (
        PlannedSimulationExecutionInput,
    )
    from policyengine_simulation_executor.run_execution.segment_contracts import (
        SegmentInput,
    )

logger = logging.getLogger(__name__)

# Modal's worker sets this to "1" in the containers it takes a snapshot from
# or restores (``run_function`` in modal/_container_entrypoint.py, Modal
# 1.6.4). Restored containers don't run the snapshot hook.
SNAPSHOT_FLAG_ENV_NAME = "MODAL_ENABLE_SNAP_RESTORE"
WARM_UP_COUNTRY = "us"
# The reform makes the warm-up calculate a reform simulation, as a request
# does: the Child Tax Credit's base amount, raised to $2,500.
WARM_UP_REFORM_PARAMETER = "gov.irs.credits.ctc.amount.base[0].amount"
WARM_UP_REFORM_VALUE = 2500
WARM_UP_UK_COUNTRY = "uk"
WARM_UP_UK_REGION = "country/northern_ireland"
# The UK reform: income tax's basic rate, raised to 21%.
WARM_UP_UK_REFORM_PARAMETER = "gov.hmrc.income_tax.rates.uk[0].rate"
WARM_UP_UK_REFORM_VALUE = 0.21


class _WarmUpUnsafeError(Exception):
    """The warm-up can't run safely before the snapshot; the message says why."""


def warm_up_first_calculation(countries: Iterable[str]) -> None:
    """Run each of the worker's countries' warm-up calculations, US first.

    ``countries`` are the worker class's ``snapshot_countries``; each v2
    simulation worker has one country.
    """
    countries = tuple(countries)
    warm_up_first_us_calculation(countries)
    warm_up_first_uk_calculation(countries)


def warm_up_first_us_calculation(countries: Iterable[str]) -> None:
    """Run the US warm-up calculation in a US worker container Modal snapshots.

    ``countries`` are the worker class's ``snapshot_countries``. Does nothing
    for a worker without the US, or in a container Modal takes no snapshot
    from. Nothing here may stop a container from starting: a failure or skip
    logs a warning, and each container's first calculation then does its
    one-time work itself, as before.
    """
    if WARM_UP_COUNTRY in tuple(countries):
        _warm_up_in_snapshotted_container(_calculate_unless_unsafe)


def warm_up_first_uk_calculation(countries: Iterable[str]) -> None:
    """Run the UK warm-up calculation in a UK worker container Modal snapshots.

    As :func:`warm_up_first_us_calculation`, for a worker with the UK.
    """
    if WARM_UP_UK_COUNTRY in tuple(countries):
        _warm_up_in_snapshotted_container(_calculate_uk_unless_unsafe)


def _warm_up_in_snapshotted_container(calculate: Callable[[], None]) -> None:
    """Run ``calculate`` in a container Modal snapshots; log, never raise."""
    if os.environ.get(SNAPSHOT_FLAG_ENV_NAME) != "1":
        return
    try:
        calculate()
    except _WarmUpUnsafeError as unsafe:
        logger.warning(
            "Warm-up calculation skipped, so each restored container's first "
            "calculation does its one-time work itself: %s",
            unsafe,
        )
    except Exception:  # noqa: BLE001  # the warm-up only makes first calls faster
        logger.warning(
            "Warm-up calculation failed; each restored container's first "
            "calculation does its one-time work itself",
            exc_info=True,
        )
    finally:
        # Free what the calculation allocated before Modal takes the snapshot.
        # policyengine-core's simulation objects refer to each other, so only
        # a collection frees them, and after a failure only once the handled
        # exception, whose traceback holds the calculation's frames, is gone.
        gc.collect()


def warm_up_segment_input() -> SegmentInput:
    """Return the warm-up's segment: a precomputed group's reform, first year.

    The group is the first whose current-law baseline the v2 cache
    precomputes for the country's first precompute year, which is also a
    segmented national run's first segment. Its simulation is the
    precompute's planned reform side for that group, given the warm-up's
    reform and planned again as a report run's reform child with that policy
    is planned.
    """
    from policyengine_simulation_executor.prebuilt_cache import (  # noqa: PLC0415  # imported here so a move of the planning code costs only the warm-up, never the app's import
        precompute_planning,
    )
    from policyengine_simulation_executor.prebuilt_cache.cache_levels import (  # noqa: PLC0415  # as above
        cache_baseline_levels,
    )
    from policyengine_simulation_executor.run_execution.segment_contracts import (  # noqa: PLC0415  # as above
        SegmentInput,
    )

    baseline_levels = cache_baseline_levels(WARM_UP_COUNTRY)
    if not baseline_levels:
        msg = f"the v2 cache precomputes no {WARM_UP_COUNTRY} baseline"
        raise _WarmUpUnsafeError(msg)
    prebuilt = precompute_planning.country_prebuilt(WARM_UP_COUNTRY)
    year = prebuilt.years[0]
    first_target = prebuilt.handlers[baseline_levels[0]].baseline_targets(year)[0]
    group = tuple(first_target.request["region_group"])
    template = precompute_planning.scoped_planned_simulation(year, group, reform=True)
    planned = _planned_with_reform(
        template, {WARM_UP_REFORM_PARAMETER: WARM_UP_REFORM_VALUE}
    )
    return SegmentInput(simulation=planned, segment_index=0, region_codes=group)


def uk_warm_up_simulation() -> PlannedSimulationExecutionInput:
    """Return the UK warm-up's simulation: Northern Ireland's reform, first year.

    It is the precompute's planned reform side for the nation, a request a
    nation's report run sends, given the warm-up's reform and planned again
    as a report run's reform child with that policy is planned.
    """
    from policyengine_simulation_executor.prebuilt_cache import (  # noqa: PLC0415  # see warm_up_segment_input
        precompute_planning,
    )

    year = precompute_planning.country_prebuilt(WARM_UP_UK_COUNTRY).years[0]
    template = precompute_planning.planned_region_simulation(
        year, WARM_UP_UK_REGION, reform=True, country=WARM_UP_UK_COUNTRY
    )
    return _planned_with_reform(
        template, {WARM_UP_UK_REFORM_PARAMETER: WARM_UP_UK_REFORM_VALUE}
    )


def _planned_with_reform(
    template: PlannedSimulationExecutionInput, reform_values: dict[str, float]
) -> PlannedSimulationExecutionInput:
    """Return ``template`` with ``reform_values`` from its year on, planned again."""
    from policyengine_simulation_contract.run_contracts import (  # noqa: PLC0415  # see warm_up_segment_input
        SimulationExecutionInput,
    )
    from policyengine_simulation_executor.run_execution import (  # noqa: PLC0415  # as above
        output_planning,
    )

    period = f"{template.year}-01-01.2100-12-31"
    reform = SimulationExecutionInput.model_validate(
        {
            **template.model_dump(mode="json", exclude={"output_plan"}),
            "policy": {
                parameter: {period: value} for parameter, value in reform_values.items()
            },
        }
    )
    return output_planning.plan_simulation_input(
        reform, output_planning.resolve_simulation_output_plan(reform)
    )


def _require_preloaded(country: str) -> None:
    """Raise ``_WarmUpUnsafeError`` unless the preload imported ``country``'s models."""
    not_preloaded = [
        module_name
        for module_name in COUNTRY_MODEL_MODULES[country]
        if module_name not in sys.modules
    ]
    if not_preloaded:
        msg = f"the preload didn't import {', '.join(not_preloaded)}"
        raise _WarmUpUnsafeError(msg)


def _calculate_uk_unless_unsafe() -> None:
    """Run the UK warm-up calculation; raise ``_WarmUpUnsafeError`` when unsafe."""
    _require_preloaded(WARM_UP_UK_COUNTRY)
    from policyengine_simulation_executor import (  # noqa: PLC0415  # resolved per call so tests can replace calculate_simulation_frames; loaded in the worker container, not at deploy time
        run_execution,
    )
    from policyengine_simulation_executor.gcp_credentials import (  # noqa: PLC0415  # as above
        skip_gcp_credential_setup,
    )

    simulation = uk_warm_up_simulation()
    prebuilt_folder = _prebuilt_folder_with_year_file(
        simulation, f"region {WARM_UP_UK_REGION}"
    )
    started = time.monotonic()
    with (
        skip_gcp_credential_setup(),
        _removing_what_the_calculation_leaves(prebuilt_folder),
    ):
        # Calculated as a simulation run's worker calculates it.
        run_execution.calculate_simulation_frames(simulation, runtime=None)
    logger.info(
        "Warm-up calculation of the reform for region %s in %s finished in %.1fs",
        WARM_UP_UK_REGION,
        simulation.year,
        time.monotonic() - started,
    )


def _calculate_unless_unsafe() -> None:
    """Run the warm-up calculation; raise ``_WarmUpUnsafeError`` when it isn't safe."""
    _require_preloaded(WARM_UP_COUNTRY)
    from policyengine_simulation_executor import (  # noqa: PLC0415  # resolved per call so tests can replace calculate_segment; loaded in the worker container, not at deploy time
        run_execution,
    )
    from policyengine_simulation_executor.gcp_credentials import (  # noqa: PLC0415  # as above
        skip_gcp_credential_setup,
    )

    segment = warm_up_segment_input()
    prebuilt_folder = _prebuilt_folder_with_year_file(
        _scoped_simulation(segment), f"region group {'+'.join(segment.region_codes)}"
    )
    started = time.monotonic()
    with (
        skip_gcp_credential_setup(),
        _removing_what_the_calculation_leaves(prebuilt_folder),
    ):
        # Sent as the fan-out sends a segment to its worker.
        run_execution.calculate_segment(segment.model_dump(mode="python"), runtime=None)
    logger.info(
        "Warm-up calculation of the reform for region group %s in %s finished in %.1fs",
        "+".join(segment.region_codes),
        segment.simulation.year,
        time.monotonic() - started,
    )


def _scoped_simulation(segment: SegmentInput) -> PlannedSimulationExecutionInput:
    """Return the segment's simulation with the region group ``calculate_segment`` sets.

    Only the prebuilt-folder lookup reads it, so it keeps the simulation's own
    output plan, not the part plan ``calculate_segment`` also applies, which
    the lookup doesn't read.
    """
    options = {
        key: value
        for key, value in segment.simulation.options.items()
        if key != "segmented"
    }
    options["region_group"] = list(segment.region_codes)
    return segment.simulation.model_copy(update={"options": options})


def _prebuilt_folder_with_year_file(
    simulation: PlannedSimulationExecutionInput, label: str
) -> Path:
    """Return the prebuilt folder holding the year file ``simulation`` loads.

    Looked up as ``calculate_simulation_frames`` looks it up: the region and
    dataset resolution, then the image's prebuilt-folder lookup, which finds
    no folder for a year file the image lacks or .py wouldn't reuse. Raises
    ``_WarmUpUnsafeError`` then, naming ``label``: the calculation would
    build the year file from its source, which it may download.
    """
    from policyengine_simulation_executor.run_execution.local_area_datasets import (  # noqa: PLC0415  # see warm_up_segment_input
        run_dataset_selection,
    )
    from policyengine_simulation_executor.run_execution.worker_inputs import (  # noqa: PLC0415  # as above
        simulation_runtime_params,
    )
    from policyengine_simulation_executor.simulation_runtime import (  # noqa: PLC0415  # resolved per call so tests can patch simulation_runtime
        _country_module,
        _prebuilt_folder,
        resolve_region,
    )

    country = simulation.geography.country
    params = simulation_runtime_params(simulation)
    region = resolve_region(
        country_module=_country_module(country), country=country, params=params
    )
    selection = run_dataset_selection(params, region=region, simulation=simulation)
    prebuilt = _prebuilt_folder(country, region, selection, simulation.year)
    if prebuilt is None:
        msg = (
            "the image holds no prebuilt year file .py would reuse for "
            f"{label} in {simulation.year}"
        )
        raise _WarmUpUnsafeError(msg)
    return Path(prebuilt.folder)


@contextlib.contextmanager
def _removing_what_the_calculation_leaves(output_folder: Path) -> Iterator[None]:
    """Remove what a calculation adds to .py's cache and the folder, even if it fails.

    .py's ``Simulation.ensure()`` caches the reform in the process under a new
    random ID and saves its output beside the year file it loaded, in
    ``output_folder``, as ``<storage ID>.h5``. Left there, both would go into
    the snapshot, taking memory and disk in every restored container. Adding
    to the cache also marks each memory threshold the process has passed
    (8, 16 and 32 GB) as warned about, once per process; the marks the
    calculation added are removed too, so a restored container's own calls
    warn when they pass a threshold.
    """
    from policyengine.core import (  # noqa: PLC0415  # resolved per call so tests can patch policyengine's cache module
        cache as policyengine_cache,
    )
    from policyengine.core.simulation import (  # noqa: PLC0415  # resolved per call so tests can patch policyengine's simulation cache
        _cache as simulation_cache,
    )

    cached_before = set(simulation_cache._cache)  # noqa: SLF001  # policyengine's LRUCache has no public listing or remove
    warned_before = set(policyengine_cache._warned_thresholds)  # noqa: SLF001  # policyengine's cache has no public way to reset one warning
    outputs_before = set(output_folder.glob("*.h5"))
    try:
        yield
    finally:
        for storage_id in [
            storage_id
            for storage_id in simulation_cache._cache  # noqa: SLF001  # as above
            if storage_id not in cached_before
        ]:
            simulation_cache._cache.pop(storage_id, None)  # noqa: SLF001  # as above
        policyengine_cache._warned_thresholds.intersection_update(warned_before)  # noqa: SLF001  # as above
        for output in set(output_folder.glob("*.h5")) - outputs_before:
            output.unlink(missing_ok=True)
