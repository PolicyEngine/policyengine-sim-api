"""The US level handlers: national, group-of-states, state and district runs.

The US precompute builds the default dataset's year file and each state's
year file of the state-level dataset (ACS-local) for 2026, 2027, 2025, 2028
and 2029, the current-law baseline of each of the 20 groups of states a
segmented nationwide run splits into, and the current-law baseline of each
state on its own state year file. A national, group or state run reads its
year file from its prebuilt folder; a district reads its state's file. A
state's year file is always prepared from that state's own source file
(``state_sources``): by the precompute, or by the first worker that needs a
year the image lacks (``prepare_run_state_folder``). The current-law
baselines of national and group runs on the default dataset, and of
single-state runs on the state-level dataset, get fixed IDs; district runs
keep random ones.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from policyengine.core.scoping_strategy import RegionGroupStrategy, RowFilterStrategy

from policyengine_simulation_executor.prebuilt_cache.levels import (
    BAKED_STATE_DATASET_SOURCE,
    BaselineScope,
    BaselineTarget,
    CountryPrebuilt,
    DatasetLevel,
    RunScope,
    SourceFileTarget,
    SubsetFilter,
    YearFileTarget,
    prebuilt_folder,
    prebuilt_year_file_folder,
    write_whole_dataset_year_files,
    year_file_name,
)
from policyengine_simulation_executor.prebuilt_cache.partition import (
    US_REGION_GROUPS,
)
from policyengine_simulation_executor.prebuilt_cache.state_datasets import (
    year_file_reuse_problem,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from types import ModuleType

    from policyengine.core import Simulation


US = "us"
# The years the US precompute builds, in build order. With parallel builds
# the order only orders submission, except for the first year: each worker
# calculates it while its memory snapshot is prepared, the deployment check
# loads its files, and API v2's repeated-calculation check takes it for a
# level of results a deployment calculated none of, when no earlier run
# recorded a pass. So it is the year most requests ask for: 2026, while a
# request without a year means 2026 (``request_policy.DEFAULT_YEAR``) and
# app v2 starts on 2026. The first year moves with those two. 2028 and 2029
# come last.
US_PREBUILT_YEARS = (2026, 2027, 2025, 2028, 2029)
_STATE_PREFIX = "state/"
_DISTRICT_PREFIX = "congressional_district/"


def _default_dataset() -> str:
    from policyengine_simulation_executor.release_bundle import (  # noqa: PLC0415  # resolved per call so tests can patch release_bundle.get_country_release_bundle
        get_country_release_bundle,
    )

    return get_country_release_bundle(US).default_dataset


def _us_country_module() -> ModuleType:
    from policyengine_simulation_executor.simulation_runtime import (  # noqa: PLC0415  # resolved per call so tests can patch simulation_runtime._country_module
        _country_module,
    )

    return _country_module(US)


def national_year_file(year: int, dataset: str | None = None) -> YearFileTarget:
    """Return the whole default dataset's year file for ``year``."""
    name = dataset or _default_dataset()
    return YearFileTarget(
        country=US,
        level=DatasetLevel.NATIONAL,
        dataset=name,
        year=year,
        subset=None,
        folder=prebuilt_folder(US, name),
    )


def _subset_from_row_filter(
    region: str, state_code: str, strategy: object
) -> SubsetFilter | None:
    if not isinstance(strategy, RowFilterStrategy):
        return None
    value = strategy.variable_value
    if not strategy.variable_name or value is None or isinstance(value, list):
        return None
    return SubsetFilter(
        region=region,
        code=state_code.upper(),
        variable=strategy.variable_name,
        value=int(value),
        scoping_strategy=strategy,
    )


def _state_year_file(year: int, dataset: str, subset: SubsetFilter) -> YearFileTarget:
    return YearFileTarget(
        country=US,
        level=DatasetLevel.STATE,
        dataset=dataset,
        year=year,
        subset=subset,
        folder=prebuilt_folder(US, dataset, subset.code),
    )


class _UsLevel:
    """What every US level shares: no targets by default, and the baked-folder rule."""

    country = US
    level: DatasetLevel
    baked_dataset_source: str | None = None

    def year_file_targets(self, year: int) -> Sequence[YearFileTarget]:  # noqa: ARG002  # a level that owns no year files
        """Return no year files: this level reads another level's."""
        return []

    def baseline_targets(self, year: int) -> Sequence[BaselineTarget]:  # noqa: ARG002  # a level without precomputed baselines
        """Return no baselines: none are precomputed at this level."""
        return []

    def source_file_targets(self) -> Sequence[SourceFileTarget]:
        """Return no source files: the US image copies none."""
        return []

    def write_year_files(
        self,
        year: int,  # noqa: ARG002  # the protocol's signature
        targets: Sequence[YearFileTarget],
        work_folder: Path,  # noqa: ARG002  # the protocol's signature
    ) -> Mapping[YearFileTarget, Path]:
        """Refuse targets: this level owns no year files."""
        if targets:
            msg = f"The US {self.level} level owns no year files"
            raise ValueError(msg)
        return {}

    def year_file_for(self, run: RunScope) -> YearFileTarget | None:  # noqa: ARG002  # overridden by every level
        """Return no year file."""
        return None

    def baked_data_folder(self, run: RunScope, data_folder: str) -> str | None:
        """Return the folder of ``run``'s year file if it is there and .py reuses it."""
        return prebuilt_year_file_folder(
            self.year_file_for(run), data_folder, year_file_reuse_problem
        )

    def baseline_scope(self, run: RunScope) -> BaselineScope | None:  # noqa: ARG002  # overridden by the levels with fixed baseline IDs
        """Return no scope: this level's baselines get random IDs."""
        return None


class UsNationalHandler(_UsLevel):
    """The unscoped nationwide run on the default dataset."""

    level = DatasetLevel.NATIONAL

    def year_file_targets(self, year: int) -> Sequence[YearFileTarget]:
        """Return the default dataset's year file."""
        return [national_year_file(year)]

    def write_year_files(
        self,
        year: int,
        targets: Sequence[YearFileTarget],
        work_folder: Path,  # noqa: ARG002  # the default dataset's source file sits in the image data folder
    ) -> Mapping[YearFileTarget, Path]:
        """Prepare each year file in the image data folder, beside its source file."""
        return write_whole_dataset_year_files(US, self.level, year, targets)

    def year_file_for(self, run: RunScope) -> YearFileTarget | None:
        """Return the default dataset's year file."""
        if not run.dataset.is_default:
            return None
        return national_year_file(run.year, run.dataset.name)

    def baseline_scope(self, run: RunScope) -> BaselineScope | None:
        """Give the unscoped nationwide run on the default dataset a fixed ID."""
        if (
            run.region.code == US
            and run.region.scoping_strategy is None
            and run.dataset.is_default
        ):
            return BaselineScope(region="national", scope_key=None)
        return None


class UsStateGroupHandler(_UsLevel):
    """The 20 groups of states a segmented nationwide run splits into."""

    level = DatasetLevel.STATE_GROUP

    def baseline_targets(self, year: int) -> Sequence[BaselineTarget]:
        """Return each group's current-law baseline, on the national year file."""
        year_file = national_year_file(year)
        return [
            BaselineTarget(
                country=US,
                level=self.level,
                year=year,
                request={
                    "country": US,
                    "scope": "macro",
                    "region_group": list(group),
                    "time_period": year,
                },
                year_file=year_file,
                label=f"group {index} of {len(US_REGION_GROUPS)}",
            )
            for index, group in enumerate(US_REGION_GROUPS, start=1)
        ]

    def year_file_for(self, run: RunScope) -> YearFileTarget | None:
        """Return the national year file, which a group's rows are filtered from."""
        if not run.dataset.is_default:
            return None
        return national_year_file(run.year, run.dataset.name)

    def baseline_scope(self, run: RunScope) -> BaselineScope | None:
        """Give a group run on the default dataset a fixed ID."""
        strategy = run.region.scoping_strategy
        if isinstance(strategy, RegionGroupStrategy) and run.dataset.is_default:
            return BaselineScope(region=run.region.code, scope_key=strategy.cache_key)
        return None


class UsStateHandler(_UsLevel):
    """A single-state run: its state's rows of the state-level dataset."""

    level = DatasetLevel.STATE
    baked_dataset_source = BAKED_STATE_DATASET_SOURCE

    def year_file_targets(self, year: int) -> Sequence[YearFileTarget]:
        """Return each state's year file, for states whose runs load another dataset.

        Each state is resolved exactly as a request for it is
        (``resolve_region`` then ``_resolve_dataset_selection``), so a bundle
        that sends states back to the default dataset gets no state files.
        """
        from policyengine_simulation_executor.simulation_runtime import (  # noqa: PLC0415  # resolved per call so tests can patch simulation_runtime helpers
            _resolve_dataset_selection,
            resolve_region,
        )

        country_module = _us_country_module()
        targets = []
        for region in country_module.model.region_registry.get_by_type("state"):
            params = {"country": US, "region": region.code, "time_period": year}
            resolution = resolve_region(
                country_module=country_module, country=US, params=params
            )
            selection = _resolve_dataset_selection(params, region_resolution=resolution)
            if selection.is_default:
                continue
            subset = (
                _subset_from_row_filter(
                    resolution.code, resolution.state_code, resolution.scoping_strategy
                )
                if resolution.state_code
                else None
            )
            if subset is None:
                msg = (
                    f"State region {resolution.code} loads {selection.name} but has no "
                    "row filter and state code to build its state file from"
                )
                raise RuntimeError(msg)
            targets.append(_state_year_file(year, selection.name, subset))
        return sorted(
            targets,
            key=lambda target: target.subset.code if target.subset else "",
        )

    def baseline_targets(self, year: int) -> Sequence[BaselineTarget]:
        """Return each state's current-law baseline, on that state's year file.

        One target per state year file, in the same order (by state code): a
        state whose runs load the default dataset gets neither, since its
        runs read the national year file and keep random baseline IDs.
        """
        return [
            BaselineTarget(
                country=US,
                level=self.level,
                year=year,
                request={
                    "country": US,
                    "scope": "macro",
                    "region": year_file.subset.region,
                    "time_period": year,
                },
                year_file=year_file,
                label=year_file.subset.region,
            )
            for year_file in self.year_file_targets(year)
            if year_file.subset is not None
        ]

    def write_year_files(
        self, year: int, targets: Sequence[YearFileTarget], work_folder: Path
    ) -> Mapping[YearFileTarget, Path]:
        """Prepare each state's year file from that state's own source file.

        The source files are the ones ``state_sources.download_state_source``
        put in ``work_folder``; no other state's households are read
        (``state_sources.prepare_state_year_file``).
        """
        from policyengine_simulation_executor.prebuilt_cache import (  # noqa: PLC0415  # the store imports simulation_runtime, which imports the handlers' settings; loaded per call
            state_sources,
        )

        if not targets:
            return {}
        datasets = {target.dataset for target in targets}
        if len(datasets) > 1:
            msg = f"One state file build covers one dataset, not {sorted(datasets)}"
            raise ValueError(msg)
        for target in targets:
            if target.year != year or target.level != self.level or not target.subset:
                msg = f"Not a {year} state year file: {target}"
                raise ValueError(msg)

        written: dict[YearFileTarget, Path] = {}
        for target in targets:
            year_file = work_folder / target.folder / year_file_name(target)
            state_sources.prepare_state_year_file(
                state_sources.downloaded_state_source(target, work_folder),
                target,
                year_file,
            )
            written[target] = year_file
        return written

    def year_file_for(self, run: RunScope) -> YearFileTarget | None:
        """Return the state's year file, or the national one on the default dataset."""
        if run.dataset.is_default:
            return national_year_file(run.year, run.dataset.name)
        if not run.region.state_code:
            return None
        subset = _subset_from_row_filter(
            run.region.code, run.region.state_code, run.region.scoping_strategy
        )
        if subset is None:
            return None
        return _state_year_file(run.year, run.dataset.name, subset)

    def baseline_scope(self, run: RunScope) -> BaselineScope | None:
        """Give a single-state run on its own state's year file a fixed ID.

        That is a run on the state-level dataset (ACS-local) whose region has
        a state code and a one-value row filter, in any year: a year the image
        has no baseline for still gets the ID, misses and computes. The
        baseline nests that state year file's identity. A state run on the
        default dataset reads the national year file and keeps a random ID.
        """
        year_file = self.year_file_for(run)
        if year_file is None or year_file.subset is None:
            return None
        return BaselineScope(
            region=run.region.code,
            scope_key=year_file.subset.scoping_strategy.cache_key,
        )


class UsDistrictHandler(_UsLevel):
    """A congressional-district run: its state's year file, filtered at run time."""

    level = DatasetLevel.DISTRICT
    baked_dataset_source = BAKED_STATE_DATASET_SOURCE

    def year_file_for(self, run: RunScope) -> YearFileTarget | None:
        """Return the district's state's year file (the national one on the default)."""
        if run.dataset.is_default:
            return national_year_file(run.year, run.dataset.name)
        state_code = run.region.state_code
        if not state_code:
            return None
        state_region = f"{_STATE_PREFIX}{state_code.lower()}"
        region = _us_country_module().model.get_region(state_region)
        subset = _subset_from_row_filter(
            state_region, state_code, getattr(region, "scoping_strategy", None)
        )
        if subset is None:
            return None
        return _state_year_file(run.year, run.dataset.name, subset)


def prepare_run_state_folder(run: RunScope) -> str:
    """Return the folder of ``run``'s state's year file, preparing it if need be.

    For a state or district run whose image has no usable year file. The file
    sits under the run's temporary dataset folder, in the folder it would have
    in the image, and is kept there while .py would reuse it. Raises
    ``RuntimeError`` for a run that isn't one state's.
    """
    from policyengine_simulation_executor.prebuilt_cache import (  # noqa: PLC0415  # the store imports simulation_runtime, which imports the handlers' settings; loaded per call
        state_sources,
    )
    from policyengine_simulation_executor.simulation_runtime import (  # noqa: PLC0415  # resolved per call so tests can patch simulation_runtime._nondefault_data_folder
        _nondefault_data_folder,
    )

    handler = us_prebuilt().handler_for_run(run)
    target = None if handler is None else handler.year_file_for(run)
    if handler is None or target is None or target.subset is None:
        msg = (
            f"US region {run.region.code} loads {run.dataset.name}, whose year "
            "files are prepared for one state at a time, but it isn't a state "
            "or a district of one"
        )
        raise RuntimeError(msg)
    work_folder = _nondefault_data_folder(
        run.country, run.dataset.name, run.dataset.uri
    )
    prepared = handler.baked_data_folder(run, work_folder)
    if prepared is not None:
        return prepared
    state_sources.download_state_source(
        state_sources.resolve_state_source_bucket(), target, Path(work_folder)
    )
    state_handler = us_prebuilt().handlers[DatasetLevel.STATE]
    written = state_handler.write_year_files(run.year, [target], Path(work_folder))
    return str(written[target].parent)


def us_level_of(run: RunScope) -> DatasetLevel | None:
    """Return a US run's level: group, national, state, district, or None."""
    if isinstance(run.region.scoping_strategy, RegionGroupStrategy):
        return DatasetLevel.STATE_GROUP
    code = run.region.code
    if code == US:
        return DatasetLevel.NATIONAL
    if code.startswith(_STATE_PREFIX):
        return DatasetLevel.STATE
    if code.startswith(_DISTRICT_PREFIX):
        return DatasetLevel.DISTRICT
    return None


def _prepare_us_baseline_outputs(baseline: Simulation) -> None:
    # The extras economic_impact_analysis applies unconditionally before
    # ensure(); a precomputed baseline must carry them, or every request
    # would fail the column check and recompute.
    from policyengine.tax_benefit_models.us.analysis import (
        configure_budgetary_impact_variables,
    )

    configure_budgetary_impact_variables(baseline, baseline)


def us_prebuilt() -> CountryPrebuilt:
    """Return the US settings, through the four US handlers.

    Year files for the nation and each state; current-law baselines for each
    group of states and each state.
    """
    handlers = (
        UsNationalHandler(),
        UsStateGroupHandler(),
        UsStateHandler(),
        UsDistrictHandler(),
    )
    return CountryPrebuilt(
        country=US,
        years=US_PREBUILT_YEARS,
        year_file_levels=(DatasetLevel.NATIONAL, DatasetLevel.STATE),
        baseline_levels=(DatasetLevel.STATE_GROUP, DatasetLevel.STATE),
        handlers={handler.level: handler for handler in handlers},
        classify=us_level_of,
        baseline_output_preparer=_prepare_us_baseline_outputs,
    )
