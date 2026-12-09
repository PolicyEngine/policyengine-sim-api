"""The UK level handlers: national, nation and local-area runs.

The UK precompute builds two whole-dataset year files for each UK year, the
same way as the US national year file: the default dataset's, which UK-wide
runs, groups of nations and single nations read, and the dense dataset's (the
one the bundle routes constituency and local-authority regions to), which
local-area breakdowns and single constituency and local-authority runs read.
UK-wide runs keep the fixed baseline ID they have today, and no UK baseline is
precomputed.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from policyengine.core.scoping_strategy import RegionGroupStrategy

from policyengine_simulation_executor.simulation_output_budget import (
    configure_budget_total_variables,
)
from policyengine_simulation_executor.stage12_cache.levels import (
    BAKED_LOCAL_AREA_DATASET_SOURCE,
    BaselineScope,
    BaselineTarget,
    CountryPrebuilt,
    DatasetLevel,
    RunScope,
    SourceFileTarget,
    YearFileTarget,
    prebuilt_folder,
    write_whole_dataset_year_files,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    from policyengine.core import Simulation

logger = logging.getLogger(__name__)

UK = "uk"
_NATION_PREFIX = "country/"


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
    """What every UK level shares today: nothing built, nothing prebuilt."""

    country = UK
    level: DatasetLevel
    baked_dataset_source: str | None = None

    def year_file_targets(self, year: int) -> Sequence[YearFileTarget]:  # noqa: ARG002  # no UK year file is prebuilt yet
        """Return no year files."""
        return []

    def baseline_targets(self, year: int) -> Sequence[BaselineTarget]:  # noqa: ARG002  # no UK baseline is precomputed yet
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
        """Refuse targets: no UK year file is built yet."""
        if targets:
            msg = f"The UK {self.level} level builds no year files yet"
            raise ValueError(msg)
        return {}

    def year_file_for(self, run: RunScope) -> YearFileTarget | None:
        """Return the default dataset's year file, which UK and nation runs read."""
        if not run.dataset.is_default:
            return None
        return _whole_dataset_year_file(
            DatasetLevel.NATIONAL, run.year, run.dataset.name
        )

    def baked_data_folder(self, run: RunScope, data_folder: str) -> str | None:  # noqa: ARG002  # no UK file is prebuilt yet
        """Return no folder: no UK file is prebuilt."""
        return None

    def baseline_scope(self, run: RunScope) -> BaselineScope | None:  # noqa: ARG002  # overridden by the national level
        """Return no scope: these baselines get random IDs."""
        return None


class UkNationalHandler(_UkLevel):
    """A UK-wide run, or a run over a group of nations, on the default dataset."""

    level = DatasetLevel.NATIONAL

    def baseline_scope(self, run: RunScope) -> BaselineScope | None:
        """Give an unscoped UK-wide run or a group of nations a fixed ID.

        A group's scope is its strategy's cache key, as it was before the
        handlers; both read the UK national year file.
        """
        if not run.dataset.is_default:
            return None
        strategy = run.region.scoping_strategy
        if run.region.code == UK and strategy is None:
            return BaselineScope(region="national", scope_key=None)
        if isinstance(strategy, RegionGroupStrategy):
            return BaselineScope(region=run.region.code, scope_key=strategy.cache_key)
        return None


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

    def year_file_for(self, run: RunScope) -> YearFileTarget | None:
        """Return the local-area dataset's whole year file."""
        if run.dataset.is_default:
            return None
        return _whole_dataset_year_file(self.level, run.year, run.dataset.name)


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
    """Return a UK run's level: local area, national, nation, or None.

    The local-area dataset comes first, because a breakdown run's region is
    ``uk`` or a nation. A dataset other than the default that the bundle does
    not route area regions to has no level. A group of nations reads the
    national year file, so it is a national run.
    """
    if not run.dataset.is_default:
        routed = _routed_area_dataset_name()
        return DatasetLevel.LOCAL_AREA if run.dataset.name == routed else None
    if run.region.code == UK or isinstance(
        run.region.scoping_strategy, RegionGroupStrategy
    ):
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
    """Return the UK settings: national and dense year files, the UK-wide fixed ID."""
    handlers = (UkNationalHandler(), UkNationHandler(), UkLocalAreaHandler())
    return CountryPrebuilt(
        country=UK,
        years=(),
        year_file_levels=(DatasetLevel.NATIONAL, DatasetLevel.LOCAL_AREA),
        baseline_levels=(),
        handlers={handler.level: handler for handler in handlers},
        classify=uk_level_of,
        baseline_output_preparer=_prepare_uk_baseline_outputs,
    )
