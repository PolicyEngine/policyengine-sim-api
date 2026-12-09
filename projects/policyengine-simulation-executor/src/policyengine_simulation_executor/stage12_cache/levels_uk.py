"""The UK level handlers: national, nation and local-area runs.

The UK national level precomputes one baseline per UK precompute year: the
UK-wide current-law baseline, computed on the default dataset's year file and
stored beside it, which UK-wide runs load under the fixed ID they already
have. Groups of nations keep a fixed ID too, but nothing sends them (API v1
sends only ``region``, and the UK has no segmented runs), so their baselines
are not precomputed. The local-area level precomputes one baseline per
local-area year file: a UK-wide local-area breakdown's current-law baseline,
under a fixed ID keyed to that year file. Nations, one-nation breakdowns and
single constituency and local-authority runs precompute nothing and keep
random IDs.

The UK settings have no years yet, so the precompute plans nothing UK and
every UK run finds no prebuilt folder; 2.2's tasks add the UK years and year
files through these handlers.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from policyengine.core.scoping_strategy import RegionGroupStrategy
from policyengine_simulation_contract.local_area_breakdown import (
    LOCAL_AREAS_BREAKDOWN,
)

from policyengine_simulation_executor.simulation_output_budget import (
    configure_budget_total_variables,
)
from policyengine_simulation_executor.stage12_cache.levels import (
    BaselineScope,
    BaselineTarget,
    CountryPrebuilt,
    DatasetLevel,
    RunScope,
    SourceFileTarget,
    YearFileTarget,
    prebuilt_folder,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    from policyengine.core import Simulation

logger = logging.getLogger(__name__)

UK = "uk"
_NATION_PREFIX = "country/"
UK_WIDE_BASELINE_LABEL = "UK-wide"
UK_LOCAL_AREA_BREAKDOWN_BASELINE_LABEL = "UK-wide local-area breakdown"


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
    """What every UK level shares: no targets of its own, and no prebuilt folder."""

    country = UK
    level: DatasetLevel
    baked_dataset_source: str | None = None

    def year_file_targets(self, year: int) -> Sequence[YearFileTarget]:  # noqa: ARG002  # no UK year file is prebuilt yet
        """Return no year files."""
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

    def baseline_scope(self, run: RunScope) -> BaselineScope | None:  # noqa: ARG002  # overridden by the national and local-area levels
        """Return no scope: these baselines get random IDs."""
        return None


class UkNationalHandler(_UkLevel):
    """A UK-wide run, or a run over a group of nations, on the default dataset."""

    level = DatasetLevel.NATIONAL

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
    """A run on the dataset the bundle routes UK area regions to."""

    level = DatasetLevel.LOCAL_AREA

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
                label=UK_LOCAL_AREA_BREAKDOWN_BASELINE_LABEL,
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


def _routed_area_dataset_name() -> str | None:
    from policyengine_simulation_executor import (  # noqa: PLC0415  # resolved per call so tests can patch the routing helper
        uk_local_authority_metadata,
    )

    try:
        return uk_local_authority_metadata.routed_uk_area_dataset_name()
    except ValueError:
        return None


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
    """Return the UK settings: the UK-wide baselines, and no years or year files yet.

    The UK-wide baselines are a UK-wide run's, on the national year file, and
    a UK-wide local-area breakdown's, on the local-area year file.
    """
    handlers = (UkNationalHandler(), UkNationHandler(), UkLocalAreaHandler())
    return CountryPrebuilt(
        country=UK,
        years=(),
        year_file_levels=(),
        baseline_levels=(DatasetLevel.NATIONAL, DatasetLevel.LOCAL_AREA),
        handlers={handler.level: handler for handler in handlers},
        classify=uk_level_of,
        baseline_output_preparer=_prepare_uk_baseline_outputs,
    )
