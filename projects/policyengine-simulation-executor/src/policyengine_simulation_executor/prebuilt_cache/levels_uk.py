"""The UK level handlers: national, nation, local-area and part runs.

The UK precompute builds two whole-dataset year files for each UK year
(2026, 2027, 2028 and 2029), the same way as the US national year file, and for
each of those years the UK-wide current-law baseline on the default
dataset's year file. UK-wide runs, groups of nations and single nations read
the default dataset's year file from its prebuilt folder; UK-wide runs also
load the baseline stored beside it, under the fixed ID they already had.
Local-area breakdowns and single constituency and local-authority runs read
the dense dataset's year file (the dataset the bundle routes constituency
and local-authority regions to), and the precompute computes a UK-wide
local-area breakdown's current-law baseline on each dense year file, under a
fixed ID keyed to that year file. Nations, one-nation breakdowns and single
constituency and local-authority runs precompute no baseline.

A run scoped to a group of regions is a part of a UK-wide run calculated in
parts (API v2's ``run_execution.partition``), or a group of nations requested
as it is, reading the year file of its dataset: the national one, or that of
the dataset area regions are routed to. Each gets a fixed ID keyed on its
group's filter, and API v2's cache precomputes the current-law result of each
part in ``partition.UK_REGION_GROUPS`` beside its year file: the UK-wide
dataset's 20 groups of constituencies and the local-area dataset's 40. The
run_simulation app's precompute builds none: its settings
(``uk_prebuilt().baseline_levels``) leave the level out.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from policyengine.core.scoping_strategy import RegionGroupStrategy
from policyengine_simulation_contract.local_area_breakdown import (
    LOCAL_AREAS_BREAKDOWN,
)

from policyengine_simulation_executor.prebuilt_cache.levels import (
    BAKED_LOCAL_AREA_DATASET_SOURCE,
    BaselineScope,
    BaselineTarget,
    CountryPrebuilt,
    DatasetLevel,
    RunScope,
    SourceFileTarget,
    YearFileTarget,
    prebuilt_folder,
    prebuilt_year_file_folder,
    write_whole_dataset_year_files,
)
from policyengine_simulation_executor.prebuilt_cache.partition import (
    UK_REGION_GROUPS,
)
from policyengine_simulation_executor.prebuilt_cache.state_datasets import (
    uk_year_file_reuse_problem,
)
from policyengine_simulation_executor.simulation_output_budget import (
    configure_budget_total_variables,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    from policyengine.core import Simulation

    from policyengine_simulation_executor.prebuilt_cache.partition import DatasetKind

logger = logging.getLogger(__name__)

UK = "uk"
# The years the UK precompute builds, in build order: 2026 first, the year
# most UK reports ask for (the first year is also the one the snapshot
# warm-up and the deployment check use, as for the US). Other years build
# their year file on the container.
UK_PREBUILT_YEARS = (2026, 2027, 2028, 2029)
_NATION_PREFIX = "country/"
UK_WIDE_BASELINE_LABEL = "UK-wide"
# The kinds of dataset a UK-wide run is split on, as ``UK_REGION_GROUPS`` keys
# them, in the order their parts' results are planned.
DEFAULT_DATASET_KIND: DatasetKind = "default"
LOCAL_AREA_DATASET_KIND: DatasetKind = "local_area"


def _default_dataset() -> str:
    from policyengine_simulation_executor.release_bundle import (  # noqa: PLC0415  # resolved per call so tests can patch release_bundle.get_country_release_bundle
        get_country_release_bundle,
    )

    return get_country_release_bundle(UK).default_dataset


def _whole_dataset_year_file(
    level: DatasetLevel, year: int, dataset: str
) -> YearFileTarget:
    return YearFileTarget(
        country=UK,
        level=level,
        dataset=dataset,
        year=year,
        subset=None,
        folder=prebuilt_folder(UK, dataset),
    )


class _UkLevel:
    """What every UK level shares: no targets by default, and the baked-folder rule."""

    country = UK
    level: DatasetLevel
    baked_dataset_source: str | None = None

    def year_file_targets(self, year: int) -> Sequence[YearFileTarget]:  # noqa: ARG002  # a level that owns no year files
        """Return no year files: this level reads another level's, or none."""
        return []

    def baseline_targets(self, year: int) -> Sequence[BaselineTarget]:  # noqa: ARG002  # a level without precomputed baselines
        """Return no baselines."""
        return []

    def source_file_targets(self) -> Sequence[SourceFileTarget]:
        """Return no source files."""
        return []

    def write_year_files(
        self,
        year: int,  # noqa: ARG002  # the protocol's signature
        targets: Sequence[YearFileTarget],
        work_folder: Path,  # noqa: ARG002  # the protocol's signature
    ) -> Mapping[YearFileTarget, Path]:
        """Refuse targets: this level owns no year files."""
        if targets:
            msg = f"The UK {self.level} level owns no year files"
            raise ValueError(msg)
        return {}

    def year_file_for(self, run: RunScope) -> YearFileTarget | None:
        """Return the default dataset's year file, which UK and nation runs read."""
        if not run.dataset.is_default:
            return None
        return _whole_dataset_year_file(
            DatasetLevel.NATIONAL, run.year, run.dataset.name
        )

    def baked_data_folder(self, run: RunScope, data_folder: str) -> str | None:
        """Return the folder of ``run``'s year file if it is there and .py reuses it."""
        return prebuilt_year_file_folder(
            self.year_file_for(run), data_folder, uk_year_file_reuse_problem
        )

    def baseline_scope(self, run: RunScope) -> BaselineScope | None:  # noqa: ARG002  # overridden by the national and local-area levels
        """Return no scope: these baselines get random IDs."""
        return None


class UkNationalHandler(_UkLevel):
    """A UK-wide run on the default dataset."""

    level = DatasetLevel.NATIONAL

    def year_file_targets(self, year: int) -> Sequence[YearFileTarget]:
        """Return the default dataset's year file."""
        return [_whole_dataset_year_file(self.level, year, _default_dataset())]

    def write_year_files(
        self,
        year: int,
        targets: Sequence[YearFileTarget],
        work_folder: Path,  # noqa: ARG002  # the default dataset's source file sits in the image data folder
    ) -> Mapping[YearFileTarget, Path]:
        """Prepare each year file in the image data folder, beside its source file."""
        return write_whole_dataset_year_files(UK, self.level, year, targets)

    def baseline_targets(self, year: int) -> Sequence[BaselineTarget]:
        """Return the UK-wide current-law baseline, on the default dataset's year file.

        The request is an unscoped UK-wide run as API v1 sends it, so its
        fixed ID is the one ``baseline_scope`` gives such a run.
        """
        return [
            BaselineTarget(
                country=UK,
                level=self.level,
                year=year,
                request={
                    "country": UK,
                    "scope": "macro",
                    "region": UK,
                    "time_period": year,
                },
                year_file=_whole_dataset_year_file(
                    self.level, year, _default_dataset()
                ),
                label=UK_WIDE_BASELINE_LABEL,
            )
        ]

    def baseline_scope(self, run: RunScope) -> BaselineScope | None:
        """Give an unscoped UK-wide run on the default dataset a fixed ID."""
        if (
            not run.dataset.is_default
            or run.region.code != UK
            or run.region.scoping_strategy is not None
        ):
            return None
        return BaselineScope(region="national", scope_key=None)


class UkNationHandler(_UkLevel):
    """A run of one of the four nations, a row filter on the default dataset."""

    level = DatasetLevel.NATION


class UkLocalAreaHandler(_UkLevel):
    """A run on the dataset the bundle routes UK area regions to.

    Local-area breakdowns, UK-wide or for one nation, and single constituency
    and local-authority runs all read that dataset's whole year file.
    """

    level = DatasetLevel.LOCAL_AREA
    baked_dataset_source = BAKED_LOCAL_AREA_DATASET_SOURCE

    def year_file_targets(self, year: int) -> Sequence[YearFileTarget]:
        """Return the routed dataset's year file, if area regions load another dataset.

        The dataset is resolved as a local-area request resolves it, so a
        bundle that routes area regions to no dataset, or to the default one,
        gets no year file here, as a bundle that sends US states back to the
        default dataset gets no state files.
        """
        dataset = _routed_area_dataset()
        if dataset is None:
            return []
        return [_whole_dataset_year_file(self.level, year, dataset)]

    def write_year_files(
        self,
        year: int,
        targets: Sequence[YearFileTarget],
        work_folder: Path,  # noqa: ARG002  # the shared writer prepares year files in the image data folder
    ) -> Mapping[YearFileTarget, Path]:
        """Prepare each year file in the image data folder, as the national levels do.

        The image holds no copy of the dense source file, so ``ensure_datasets``
        downloads it into the data folder before writing the year file.
        """
        return write_whole_dataset_year_files(UK, self.level, year, targets)

    def baseline_targets(self, year: int) -> Sequence[BaselineTarget]:
        """Return the UK-wide local-area breakdown's current-law baseline.

        One per local-area year file: the request a UK-wide breakdown sends,
        computed on that year file.
        """
        return [
            BaselineTarget(
                country=UK,
                level=self.level,
                year=year,
                request={
                    "country": UK,
                    "scope": "macro",
                    "region": UK,
                    "time_period": year,
                    "breakdown": LOCAL_AREAS_BREAKDOWN,
                },
                year_file=year_file,
                label="UK-wide local-area breakdown",
            )
            for year_file in self.year_file_targets(year)
        ]

    def year_file_for(self, run: RunScope) -> YearFileTarget | None:
        """Return the local-area dataset's whole year file."""
        if run.dataset.is_default:
            return None
        return _whole_dataset_year_file(self.level, run.year, run.dataset.name)

    def baseline_scope(self, run: RunScope) -> BaselineScope | None:
        """Give the baseline of a UK-wide run of the whole dataset a fixed ID.

        That run is a UK-wide local-area breakdown, which simulates the whole
        local-area dataset as a UK-wide run simulates the national one; the
        year file's identity names the dataset, so the two IDs differ. A
        one-nation breakdown and a single constituency or local-authority run
        filter the dataset and keep random IDs.
        """
        if (
            run.dataset.is_default
            or run.region.code != UK
            or run.region.scoping_strategy is not None
        ):
            return None
        return BaselineScope(region="national", scope_key=None)


class UkRegionGroupHandler(_UkLevel):
    """A UK run scoped to a group of regions: a part, or a group of nations.

    A part is one of a UK-wide run's parts, on a dataset with parts in
    ``UK_REGION_GROUPS`` (both UK datasets). It reads the whole year file of
    its dataset, which
    the national or the local-area level builds, and gets a fixed ID keyed on
    its group's filter, as a group of nations always has.
    """

    level = DatasetLevel.REGION_GROUP
    # Reported only by a run of a dataset other than the default
    # (``levels.prebuilt_dataset_folder``): for this level, a part on the
    # local-area dataset.
    baked_dataset_source = BAKED_LOCAL_AREA_DATASET_SOURCE

    def baseline_targets(self, year: int) -> Sequence[BaselineTarget]:
        """Return each part's current-law result, by dataset kind, in part order.

        The default dataset's parts on its national year file first, then the
        local-area dataset's on its year file, when the bundle routes area
        regions to one. A dataset kind without parts has none.
        """
        year_files: list[tuple[DatasetKind, YearFileTarget]] = [
            (
                DEFAULT_DATASET_KIND,
                _whole_dataset_year_file(
                    DatasetLevel.NATIONAL, year, _default_dataset()
                ),
            ),
            *(
                (LOCAL_AREA_DATASET_KIND, year_file)
                for year_file in UkLocalAreaHandler().year_file_targets(year)
            ),
        ]
        return [
            BaselineTarget(
                country=UK,
                level=self.level,
                year=year,
                request={
                    "country": UK,
                    "scope": "macro",
                    "region": UK,
                    "region_group": list(group),
                    "time_period": year,
                },
                year_file=year_file,
                label=f"UK part {index} on the {dataset_kind} dataset",
            )
            for dataset_kind, year_file in year_files
            for index, group in enumerate(UK_REGION_GROUPS.get(dataset_kind, ()))
        ]

    def year_file_for(self, run: RunScope) -> YearFileTarget | None:
        """Return the whole year file of the run's dataset: national or local-area."""
        level = (
            DatasetLevel.NATIONAL if run.dataset.is_default else DatasetLevel.LOCAL_AREA
        )
        return _whole_dataset_year_file(level, run.year, run.dataset.name)

    def baseline_scope(self, run: RunScope) -> BaselineScope | None:
        """Give a group of regions a fixed ID, keyed on its strategy's cache key."""
        strategy = run.region.scoping_strategy
        if not isinstance(strategy, RegionGroupStrategy):
            return None
        return BaselineScope(region=run.region.code, scope_key=strategy.cache_key)


def _routed_area_dataset_name() -> str | None:
    from policyengine_simulation_executor import (  # noqa: PLC0415  # resolved per call so tests can patch the routing helper
        uk_local_authority_metadata,
    )

    try:
        return uk_local_authority_metadata.routed_uk_area_dataset_name()
    except ValueError:
        return None


def _routed_area_dataset() -> str | None:
    """Return the managed name of the dataset a local-area request loads, or None.

    None when the bundle routes area regions to no dataset, or to the default
    dataset, which the national level already builds.
    """
    from policyengine_simulation_executor.region_resolution import (  # noqa: PLC0415  # loaded per call, as the US state level resolves its regions
        RegionResolution,
    )
    from policyengine_simulation_executor.simulation_runtime import (  # noqa: PLC0415  # resolved per call so tests can patch simulation_runtime helpers
        _resolve_dataset_selection,
    )

    name = _routed_area_dataset_name()
    if name is None:
        return None
    selection = _resolve_dataset_selection(
        {"country": UK},
        region_resolution=RegionResolution(code=UK, dataset_reference=name),
    )
    return None if selection.is_default else selection.name


def uk_level_of(run: RunScope) -> DatasetLevel | None:
    """Return a UK run's level: part, local area, national, nation, or None.

    A dataset other than the default that the bundle does not route area
    regions to has no level. A run scoped to a group of regions has the part
    level, on either dataset, though only a dataset with parts has part
    results. Otherwise the local-area dataset comes first, because a
    breakdown run's region is ``uk`` or a nation.
    """
    if not run.dataset.is_default and run.dataset.name != _routed_area_dataset_name():
        return None
    if isinstance(run.region.scoping_strategy, RegionGroupStrategy):
        return DatasetLevel.REGION_GROUP
    if not run.dataset.is_default:
        return DatasetLevel.LOCAL_AREA
    if run.region.code == UK:
        return DatasetLevel.NATIONAL
    if run.region.code.startswith(_NATION_PREFIX):
        return DatasetLevel.NATION
    return None


def _prepare_uk_baseline_outputs(baseline: Simulation) -> None:
    """Add the budget totals every UK request adds before ``ensure()``.

    A precomputed baseline must carry them, or every request would fail the
    artifact's column check and recompute.
    """
    configure_budget_total_variables(UK, baseline)


def uk_prebuilt() -> CountryPrebuilt:
    """Return the UK settings: national and dense year files, UK-wide baselines.

    The UK-wide run's baseline is precomputed on each national year file, and
    the UK-wide local-area breakdown's on each dense year file. The part level
    has a handler, so its runs read their year file and keep their fixed ID,
    but no baselines here: only API v2's cache (``cache_levels``) builds them.
    """
    handlers = (
        UkNationalHandler(),
        UkNationHandler(),
        UkLocalAreaHandler(),
        UkRegionGroupHandler(),
    )
    return CountryPrebuilt(
        country=UK,
        years=UK_PREBUILT_YEARS,
        year_file_levels=(DatasetLevel.NATIONAL, DatasetLevel.LOCAL_AREA),
        baseline_levels=(DatasetLevel.NATIONAL, DatasetLevel.LOCAL_AREA),
        handlers={handler.level: handler for handler in handlers},
        classify=uk_level_of,
        baseline_output_preparer=_prepare_uk_baseline_outputs,
    )
