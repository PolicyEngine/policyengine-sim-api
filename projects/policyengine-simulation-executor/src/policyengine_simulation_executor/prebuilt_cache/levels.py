"""Prebuilt year files and baselines, by country and dataset level.

A dataset level names one kind of run by the households it simulates: a US
national, group-of-states, state or congressional-district run, or a UK
national, nation or local-area run. One handler per country and level says
which year files and current-law baselines the precompute builds for a year,
how to write those year files, which year file a run reads, which prebuilt
folder holds it, and whether the run's current-law baseline gets a fixed ID.
Each country's settings say which years and levels are precomputed.

The handlers never build a key, touch the store or read a manifest: each app
turns a ``YearFileTarget`` into its own identity. The run_simulation app
imports these modules; API v2 modules must not import the run_simulation
feature modules (``tests/test_segmentation_foundation.py``), so
nothing here does either.

Every prebuilt file lands under the image data folder at
``prebuilt/<country>/<dataset>/<subset code or "all">/``: year files as
``<stem>_year_<year>.h5`` and baselines beside the year file they were
computed on, which is where .py's ``Simulation.ensure()`` looks for them.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from policyengine.core import Simulation
    from policyengine.core.scoping_strategy import RowFilterStrategy

    from policyengine_simulation_executor.region_resolution import RegionResolution
    from policyengine_simulation_executor.simulation_runtime import DatasetSelection

logger = logging.getLogger(__name__)

PREBUILT_DIRECTORY = "prebuilt"
WHOLE_DATASET_FOLDER = "all"
# Values of the run's ``dataset_source`` attribute when its region loads a
# non-default dataset: read from the image's prebuilt file (a US state's rows
# of the state-level dataset, or the UK dense dataset's whole year), or
# prepared by the run (a US state's from its own source file, a UK year file
# from the whole dataset).
BAKED_STATE_DATASET_SOURCE = "baked_state"
BAKED_LOCAL_AREA_DATASET_SOURCE = "baked_local_area"
ON_DEMAND_DATASET_SOURCE = "on_demand"


class DatasetLevel(StrEnum):
    """The kinds of run a prebuilt file can serve, named by the households simulated."""

    NATIONAL = "national"
    STATE_GROUP = "state_group"
    STATE = "state"
    DISTRICT = "district"
    NATION = "nation"
    LOCAL_AREA = "local_area"
    # A UK run scoped to a group of regions: a part of a UK-wide run, on a
    # dataset with parts, or a group of nations.
    REGION_GROUP = "region_group"


def prebuilt_folder(country: str, dataset: str, subset_code: str | None = None) -> str:
    """Return a prebuilt folder relative to the image data folder."""
    return (
        f"{PREBUILT_DIRECTORY}/{country.lower()}/{dataset}/"
        f"{subset_code or WHOLE_DATASET_FOLDER}"
    )


@dataclass(frozen=True)
class SubsetFilter:
    """The households a subset's year file keeps: rows where ``variable`` is ``value``.

    ``code`` names the subset's image folder, such as ``CA``.
    """

    region: str
    code: str
    variable: str
    value: int
    scoping_strategy: RowFilterStrategy = field(compare=False, repr=False)


@dataclass(frozen=True)
class YearFileTarget:
    """One year file a level owns: a dataset's whole year, or one subset's rows of it.

    ``folder`` is where the image keeps it, relative to the data folder.
    """

    country: str
    level: DatasetLevel
    dataset: str
    year: int
    subset: SubsetFilter | None
    folder: str


@dataclass(frozen=True)
class RunScope:
    """The resolved facts of one run that the handlers look at."""

    country: str
    year: int
    region: RegionResolution
    dataset: DatasetSelection


@dataclass(frozen=True)
class BaselineScope:
    """The region label and scoping key a fixed baseline ID is computed from.

    ``scope_key`` is the scoping strategy's ``cache_key``; None for a run of a
    whole dataset.
    """

    region: str
    scope_key: str | None


@dataclass(frozen=True)
class BaselineTarget:
    """One current-law baseline the precompute builds.

    ``request`` is the request the runtime would receive for it, with scope
    ``macro`` and no policy; ``year_file`` is the file it runs on, and so the
    folder it lands in.
    """

    country: str
    level: DatasetLevel
    year: int
    request: Mapping[str, Any] = field(compare=False)
    year_file: YearFileTarget
    label: str


@dataclass(frozen=True)
class SourceFileTarget:
    """A bundle dataset the image holds as is, in ``folder``."""

    country: str
    level: DatasetLevel
    dataset: str
    folder: str


@dataclass(frozen=True)
class PrebuiltFolder:
    """The prebuilt folder a run reads, and the ``dataset_source`` it reports.

    ``dataset_source`` is None for a run of the default dataset, which
    reports none.
    """

    folder: str
    dataset_source: str | None


class LevelHandler(Protocol):
    """What one country and dataset level builds, and what its runs read."""

    @property
    def country(self) -> str:
        """The country, such as ``us``."""
        ...

    @property
    def level(self) -> DatasetLevel:
        """The dataset level this handler covers."""
        ...

    @property
    def baked_dataset_source(self) -> str | None:
        """The ``dataset_source`` a run reports when it reads a prebuilt file."""
        ...

    def year_file_targets(self, year: int) -> Sequence[YearFileTarget]:
        """Return the year files this level owns for ``year``."""
        ...

    def baseline_targets(self, year: int) -> Sequence[BaselineTarget]:
        """Return the current-law baselines this level precomputes for ``year``."""
        ...

    def source_file_targets(self) -> Sequence[SourceFileTarget]:
        """Return the bundle datasets this level copies into the image."""
        ...

    def write_year_files(
        self, year: int, targets: Sequence[YearFileTarget], work_folder: Path
    ) -> Mapping[YearFileTarget, Path]:
        """Write ``targets`` (all this level's, for ``year``) and return each file."""
        ...

    def year_file_for(self, run: RunScope) -> YearFileTarget | None:
        """Return the year file ``run`` reads, or None when none applies."""
        ...

    def baked_data_folder(self, run: RunScope, data_folder: str) -> str | None:
        """Return the prebuilt folder holding ``run``'s usable year file, or None."""
        ...

    def baseline_scope(self, run: RunScope) -> BaselineScope | None:
        """Return the scope of ``run``'s fixed baseline ID, or None for a random ID."""
        ...


@dataclass(frozen=True)
class CountryPrebuilt:
    """One country's handlers and the years and levels its precompute builds.

    ``years`` are in submission order. ``classify`` names a run's level and
    ``baseline_output_preparer`` adds the output variables a precomputed
    baseline must carry.
    """

    country: str
    years: tuple[int, ...]
    year_file_levels: tuple[DatasetLevel, ...]
    baseline_levels: tuple[DatasetLevel, ...]
    handlers: Mapping[DatasetLevel, LevelHandler]
    classify: Callable[[RunScope], DatasetLevel | None] = field(repr=False)
    baseline_output_preparer: Callable[[Simulation], None] = field(repr=False)

    def level_of(self, run: RunScope) -> DatasetLevel | None:
        """Return ``run``'s level, or None when no handler covers it.

        Never raises: it runs on the request path, where a failure to
        classify means only that nothing prebuilt applies.
        """
        try:
            level = self.classify(run)
        except Exception:  # noqa: BLE001  # the request path never fails over a prebuilt-file lookup; the failure is logged
            logger.warning(
                "Could not name the dataset level of %s region %s; reading no "
                "prebuilt file",
                run.country,
                run.region.code,
                exc_info=True,
            )
            return None
        return level if level in self.handlers else None

    def handler_for_run(self, run: RunScope) -> LevelHandler | None:
        """Return the handler of ``run``'s level, or None."""
        level = self.level_of(run)
        return None if level is None else self.handlers[level]

    def prepare_baseline_outputs(self, baseline: Simulation) -> None:
        """Add the output variables a precomputed baseline must carry."""
        self.baseline_output_preparer(baseline)


def prebuilt_for(country: str) -> CountryPrebuilt | None:
    """Return a country's prebuilt-file settings, or None for another country."""
    normalized = country.lower()
    if normalized == "us":
        from policyengine_simulation_executor.prebuilt_cache import (  # noqa: PLC0415  # the US handlers load the US registry helpers; loaded per call
            levels_us,
        )

        return levels_us.us_prebuilt()
    if normalized == "uk":
        from policyengine_simulation_executor.prebuilt_cache import (  # noqa: PLC0415  # the UK handlers load the UK metadata helpers; loaded per call
            levels_uk,
        )

        return levels_uk.uk_prebuilt()
    return None


def handler_for(country: str, level: DatasetLevel) -> LevelHandler:
    """Return one country's handler for ``level``; ``KeyError`` when it has none."""
    prebuilt = prebuilt_for(country)
    if prebuilt is None:
        raise KeyError(country)
    return prebuilt.handlers[level]


def dataset_stem(target: YearFileTarget) -> str:
    """Return the certified dataset's file name without its suffix."""
    from policyengine.provenance.manifest import (
        dataset_logical_name,
        resolve_dataset_reference,
    )

    return dataset_logical_name(
        resolve_dataset_reference(target.country, target.dataset)
    )


def year_file_name(target: YearFileTarget) -> str:
    """Return the basename .py's ``ensure_datasets`` resolves for a year file."""
    return f"{dataset_stem(target)}_year_{target.year}.h5"


def write_whole_dataset_year_files(
    country: str,
    level: DatasetLevel,
    year: int,
    targets: Sequence[YearFileTarget],
) -> Mapping[YearFileTarget, Path]:
    """Prepare each whole-dataset year file in the image data folder.

    The US and UK national levels write their default dataset's year files
    this way, and the UK local-area level its dense dataset's: the country's
    ``ensure_datasets`` runs in the image data folder, beside the default
    dataset's source file the bundle installed there, and downloads any other
    dataset's source file there first, so the file is the one a request would
    prepare. Refuses a target of another country or level, or one that keeps
    a subset of the rows.
    """
    from policyengine_simulation_executor.simulation_runtime import (  # noqa: PLC0415  # resolved per call so tests can patch _country_module and resolve_data_folder
        _country_module,
        resolve_data_folder,
    )

    data_folder = resolve_data_folder()
    written: dict[YearFileTarget, Path] = {}
    for target in targets:
        if (
            target.country != country
            or target.level != level
            or target.subset is not None
        ):
            msg = f"Not a whole-dataset {level} year file of {country}: {target}"
            raise ValueError(msg)
        _country_module(country).ensure_datasets(
            datasets=[target.dataset], years=[year], data_folder=data_folder
        )
        year_file = Path(data_folder) / year_file_name(target)
        if not year_file.exists():
            msg = f"ensure_datasets produced no file at {year_file}"
            raise RuntimeError(msg)
        written[target] = year_file
    return written


def prebuilt_year_file_folder(
    target: YearFileTarget | None,
    data_folder: str,
    reuse_problem: Callable[[Path, str], str | None],
) -> str | None:
    """Return the folder of ``target``'s year file if it is there and .py reuses it.

    ``reuse_problem`` is the country's copy of the checks .py's
    ``ensure_datasets`` runs before reusing a year file: it returns why the
    file would be rebuilt, or None. A file that fails them would make
    ``ensure_datasets`` rebuild the whole dataset inside the prebuilt folder,
    so the run prepares its year file elsewhere (``run_dataset_folder``).
    """
    if target is None:
        return None
    folder = Path(data_folder) / target.folder
    year_file = folder / year_file_name(target)
    if not year_file.is_file():
        return None
    try:
        problem = reuse_problem(year_file, target.dataset)
    except ImportError:
        # The reuse checks read private .py helpers. If an upgrade moves one,
        # the run prepares its dataset. A US state's preparation needs the
        # same helpers, so there the precompute fails first, and with it the
        # deployment.
        logger.warning(
            "Not reading the prebuilt year file %s: .py's year-file reuse "
            "checks could not be imported",
            year_file,
        )
        return None
    if problem is not None:
        logger.warning("Not reading the prebuilt year file %s: %s", year_file, problem)
        return None
    return str(folder)


def prebuilt_dataset_folder(run: RunScope, data_folder: str) -> PrebuiltFolder | None:
    """Return the prebuilt folder ``run`` reads its year file from, or None.

    None, for a run no handler covers, a year file the image lacks or one .py
    would not reuse, means the run prepares its year file
    (``run_dataset_folder``). Never raises, so a lookup failure costs a
    dataset build, never a request.
    """
    try:
        prebuilt = prebuilt_for(run.country)
        handler = None if prebuilt is None else prebuilt.handler_for_run(run)
        folder = (
            None if handler is None else handler.baked_data_folder(run, data_folder)
        )
    except Exception:  # noqa: BLE001  # the request path never fails over a prebuilt-file lookup; the failure is logged
        logger.warning(
            "Could not look up the prebuilt year file of %s region %s; "
            "preparing the dataset instead",
            run.country,
            run.region.code,
            exc_info=True,
        )
        return None
    if handler is None or folder is None:
        return None
    # A run of the default dataset reports no source, whatever its level: the
    # UK part level serves both UK datasets.
    return PrebuiltFolder(
        folder=folder,
        dataset_source=None if run.dataset.is_default else handler.baked_dataset_source,
    )


def run_dataset_folder(run: RunScope, data_folder: str) -> PrebuiltFolder | None:
    """Return the folder ``run`` reads its year file from, or None.

    The image's prebuilt folder comes first (``prebuilt_dataset_folder``). A
    US run of another dataset than the default that has none, a state's or a
    district's, gets the folder its state's year file is prepared in here,
    from the state's own source file; it reports ``on_demand``. The folder is
    the same for every run of the state, so a later one in the same container
    reuses the file. Raises ``RuntimeError`` when the state's source file
    can't be used, and for a US run of such a dataset that isn't one state's:
    .py would prepare the whole dataset for it, which takes more memory than a
    worker reserves.

    None keeps the folders .py prepares the dataset in: the data folder's root
    for the default dataset, and a temporary folder for any other UK one.
    """
    prebuilt = prebuilt_dataset_folder(run, data_folder)
    if prebuilt is not None or run.dataset.is_default or run.country.lower() != "us":
        return prebuilt
    from policyengine_simulation_executor.prebuilt_cache import (  # noqa: PLC0415  # the US handlers load the US registry helpers; loaded per call
        levels_us,
    )

    return PrebuiltFolder(
        folder=levels_us.prepare_run_state_folder(run),
        dataset_source=ON_DEMAND_DATASET_SOURCE,
    )
