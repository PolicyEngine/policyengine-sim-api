"""Validated prebuilt cache loading with calculation fallback."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from policyengine.core import Simulation
from policyengine.core.simulation import _cache
from policyengine_simulation_contract.run_contracts import (
    OutputPlan,
    PlannedSimulationExecutionInput,
    SimulationRole,
)
from pydantic import PrivateAttr

from policyengine_simulation_executor.prebuilt_cache.cache_levels import (
    DATASET_KEYED_LEVELS,
    WHOLE_DATASET_LEVELS,
    cache_baseline_levels,
)
from policyengine_simulation_executor.prebuilt_cache.keys import (
    BaselineCacheIdentity,
    collect_baseline_identity,
    collect_state_baseline_identity,
    collect_state_dataset_identity,
)
from policyengine_simulation_executor.prebuilt_cache.levels import (
    DatasetLevel,
    prebuilt_for,
)
from policyengine_simulation_executor.stored_output import has_stored_output

from .output_planning import validate_output_frames

if TYPE_CHECKING:
    from collections.abc import Mapping

    from policyengine_simulation_contract.installed_bundle import ResolvedBundle

    from policyengine_simulation_executor.prebuilt_cache.levels import (
        LevelHandler,
        RunScope,
    )

logger = logging.getLogger(__name__)

CACHE_HIT = "hit"
CACHE_INCOMPLETE = "incomplete"
CACHE_MISS = "miss"


def qualifying_cache_identity(
    simulation: PlannedSimulationExecutionInput,
    *,
    resolved: ResolvedBundle,
    run: RunScope,
    spm: Mapping[str, Any] | None,
) -> BaselineCacheIdentity | None:
    """Return a safe cache identity, or None for an ineligible simulation.

    A simulation qualifies when it is a current-law baseline, its level (from
    the level handlers) is one the cache precomputes baselines for
    (``cache_levels``), and the level's handler gives it a baseline scope,
    which enters the identity. Then:

    * for a country whose cache covers whole-dataset levels (the UK's
      ``national`` and ``local_area``), a run at one of them or at its part
      level (``region_group``) is keyed on the year file of the dataset it
      reads, its region code or its group's codes, and its scope's key: none
      for the UK-wide run, on the default or the dense local-area dataset,
      whose baselines the cache precomputes; a group's strategy key for a
      part of a UK-wide run, on a dataset with parts, whose baselines the
      cache precomputes too, or a group of nations, which gets a fixed ID but no
      precomputed file. Nations, one-nation local-area runs and other runs
      get no scope from their handler, so no identity;
    * otherwise a run with a region group needs a group that lists only
      states, at the group level, and a scope key; it is keyed on the
      default dataset's year file;
    * a run without one needs the single-state level, and is keyed on the
      state year file its handler says it reads. A state on the default
      dataset gets no scope from its handler, so no identity.

    A lookup that fails gives no identity, so the run computes its baseline
    instead of failing.
    """
    if not _is_current_law_baseline(simulation):
        return None
    if any(
        level in WHOLE_DATASET_LEVELS for level in cache_baseline_levels(run.country)
    ):
        return _whole_dataset_identity(simulation, resolved=resolved, run=run, spm=spm)
    if "region_group" in simulation.options:
        return _state_group_identity(simulation, resolved=resolved, run=run, spm=spm)
    cached = _cached_level_scope(run, DatasetLevel.STATE)
    if cached is None:
        return None
    handler, scope_key = cached
    return _single_state_identity(
        simulation,
        resolved=resolved,
        run=run,
        handler=handler,
        scope_key=scope_key,
        spm=spm,
    )


def _state_group_identity(
    simulation: PlannedSimulationExecutionInput,
    *,
    resolved: ResolvedBundle,
    run: RunScope,
    spm: Mapping[str, Any] | None,
) -> BaselineCacheIdentity | None:
    """Return the identity of a group of states' run, or None.

    The group must list only states, and its level must give it a scope key.
    """
    region_codes = _state_region_group(simulation)
    if region_codes is None:
        return None
    cached = _cached_level_scope(run, DatasetLevel.STATE_GROUP)
    if cached is None:
        return None
    _handler, scope_key = cached
    return collect_baseline_identity(
        simulation,
        resolved=resolved,
        region_codes=region_codes,
        scope_key=scope_key,
        spm=spm,
    )


def _whole_dataset_identity(
    simulation: PlannedSimulationExecutionInput,
    *,
    resolved: ResolvedBundle,
    run: RunScope,
    spm: Mapping[str, Any] | None,
) -> BaselineCacheIdentity | None:
    """Return the identity of a run at a whole-dataset level or a part, or None.

    The run's level must be ``national``, ``local_area`` or ``region_group``
    (``DATASET_KEYED_LEVELS``) and one the cache precomputes baselines for,
    and its handler must give it a scope. The
    identity is keyed on the year file of the dataset the run reads
    (``run.dataset``), so the default and the dense dataset's UK-wide
    baselines get different IDs. A lookup that fails, the year file's
    identity included, gives None and is logged.
    """
    region_codes = _whole_dataset_region_codes(simulation, run)
    if region_codes is None:
        return None
    try:
        prebuilt = prebuilt_for(run.country)
        if prebuilt is None:
            return None
        level = prebuilt.level_of(run)
        if (
            level is None
            or level not in DATASET_KEYED_LEVELS
            or level not in cache_baseline_levels(run.country)
        ):
            return None
        scope = prebuilt.handlers[level].baseline_scope(run)
        if scope is None:
            return None
        return collect_baseline_identity(
            simulation,
            resolved=resolved,
            region_codes=region_codes,
            scope_key=scope.scope_key,
            spm=spm,
            dataset=run.dataset.name,
        )
    except Exception:  # noqa: BLE001  # a lookup failure costs a computed baseline, never the request; it is logged
        logger.warning(
            "Could not look up the baseline identity of %s region %s; computing "
            "its baseline under a random ID",
            run.country,
            run.region.code,
            exc_info=True,
        )
        return None


def _whole_dataset_region_codes(
    simulation: PlannedSimulationExecutionInput, run: RunScope
) -> tuple[str, ...] | None:
    """Return a run's region codes: its group's, else its region's; None if invalid."""
    if "region_group" not in simulation.options:
        return (run.region.code,)
    raw_group = simulation.options.get("region_group")
    if not isinstance(raw_group, list) or not raw_group:
        return None
    codes = tuple(code for code in raw_group if isinstance(code, str))
    return codes if len(codes) == len(raw_group) else None


def _is_current_law_baseline(simulation: PlannedSimulationExecutionInput) -> bool:
    """Whether a simulation is a baseline with no reform."""
    return simulation.role is SimulationRole.BASELINE and not simulation.policy


def _state_region_group(
    simulation: PlannedSimulationExecutionInput,
) -> tuple[str, ...] | None:
    """Return the simulation's non-empty group of state regions, or None."""
    raw_group = simulation.options.get("region_group")
    if not isinstance(raw_group, list) or not raw_group:
        return None
    if any(
        not isinstance(code, str) or not code.startswith("state/") for code in raw_group
    ):
        return None
    return tuple(code for code in raw_group if isinstance(code, str))


def _cached_level_scope(
    run: RunScope, level: DatasetLevel
) -> tuple[LevelHandler, str] | None:
    """Return the handler and scope key of a run at ``level``, if the cache covers it.

    The level's handler decides the scope, including which dataset the run
    must read. None when ``level`` is not one the cache precomputes baselines
    for, the run's country has no handlers or the run is at another level,
    the handler gives no scope or no key, or the lookup fails, loading the
    handler settings included.
    """
    if level not in cache_baseline_levels(run.country):
        return None
    try:
        prebuilt = prebuilt_for(run.country)
        if prebuilt is None or prebuilt.level_of(run) is not level:
            return None
        handler = prebuilt.handlers[level]
        scope = handler.baseline_scope(run)
    except Exception:  # noqa: BLE001  # a lookup failure costs a computed baseline, never the request; it is logged
        logger.warning(
            "Could not look up the baseline scope of %s region %s; computing "
            "its baseline under a random ID",
            run.country,
            run.region.code,
            exc_info=True,
        )
        return None
    scope_key = None if scope is None else scope.scope_key
    if not isinstance(scope_key, str) or not scope_key:
        return None
    return handler, scope_key


def _single_state_identity(  # noqa: PLR0913  # the simulation, then what the handler and run give its key
    simulation: PlannedSimulationExecutionInput,
    *,
    resolved: ResolvedBundle,
    run: RunScope,
    handler: LevelHandler,
    scope_key: str,
    spm: Mapping[str, Any] | None,
) -> BaselineCacheIdentity | None:
    """Return a single state's identity, keyed on its state year file, or None.

    The state's region code is the identity's only region. None when the
    handler names no state year file for the run, or the file's identity
    can't be collected from the installed bundle.
    """
    try:
        year_file = handler.year_file_for(run)
        if (
            year_file is None
            or year_file.level is not DatasetLevel.STATE
            or year_file.subset is None
        ):
            return None
        state_dataset = collect_state_dataset_identity(
            resolved,
            country=simulation.geography.country,
            year=simulation.year,
            dataset=year_file.dataset,
            state_code=year_file.subset.code,
            state_fips=year_file.subset.value,
            filter_variable=year_file.subset.variable,
        )
    except Exception:  # noqa: BLE001  # a lookup failure costs a computed baseline, never the request; it is logged
        logger.warning(
            "Could not look up the state year file of %s region %s; computing "
            "its baseline under a random ID",
            run.country,
            run.region.code,
            exc_info=True,
        )
        return None
    return collect_state_baseline_identity(
        simulation,
        state_dataset=state_dataset,
        region_code=run.region.code,
        scope_key=scope_key,
        spm=spm,
    )


class CachedSimulation(Simulation):
    """A deterministic baseline that validates any loaded prebuilt cache."""

    _output_plan: OutputPlan | None = PrivateAttr(default=None)
    _computed_this_process: bool = PrivateAttr(default=False)
    _cache_outcome: str | None = PrivateAttr(default=None)

    @property
    def cache_outcome(self) -> str | None:
        """The first cache outcome of ``ensure``: hit, incomplete or miss."""
        return self._cache_outcome

    def configure_prebuilt_cache(self, output_plan: OutputPlan) -> None:
        """Set the output plan a loaded cache file must satisfy."""
        self._output_plan = output_plan

    def run(self) -> None:
        """Calculate the simulation, noting that this process computed it."""
        self._computed_this_process = True
        super().run()

    def _record_outcome(self, outcome: str) -> None:
        if self._cache_outcome is None:
            self._cache_outcome = outcome

    def ensure(self) -> None:
        """Load or calculate the output, then check any loaded file.

        A file that fails the output plan is recalculated and saved again, and
        .py's in-memory cache is cleared, because it still holds the incomplete
        output and offers no way to replace one entry. The next ``ensure`` then
        loads the saved file. When .py's ``ensure`` calculates although a file
        or cache entry was stored, .py refused it (from 6.21.0 it reuses a US
        output only for a run with the same inputs, reforms, scope, output
        columns and package versions), and the outcome is incomplete. Raises
        ``RuntimeError`` when a file was loaded but no output plan was
        configured.
        """
        self._computed_this_process = False
        stored = self._cache_outcome is None and has_stored_output(self)
        super().ensure()
        if self._computed_this_process:
            if stored:
                logger.warning(
                    "Prebuilt cache %s was stored, but .py would not reuse it; "
                    "calculated it again",
                    self.id,
                )
            self._record_outcome(CACHE_INCOMPLETE if stored else CACHE_MISS)
            return
        plan = self._output_plan
        if plan is None:
            msg = "API v2 cached simulation has no output plan"
            raise RuntimeError(msg)
        data = getattr(getattr(self, "output_dataset", None), "data", None)
        entity_data = getattr(data, "entity_data", None)
        # Recalculate after leaving the except block. An error raised inside
        # it would carry the output-plan error as its context, and the
        # telemetry error report groups an error by its first traceback.
        try:
            validate_output_frames(entity_data or {}, plan)
        except (TypeError, ValueError):
            logger.warning(
                "Prebuilt cache %s is incomplete; recalculating",
                self.id,
            )
            output_is_incomplete = True
        else:
            output_is_incomplete = False
        if output_is_incomplete:
            self._record_outcome(CACHE_INCOMPLETE)
            self.run()
            self.save()
            _cache.clear()
            return
        self._record_outcome(CACHE_HIT)
