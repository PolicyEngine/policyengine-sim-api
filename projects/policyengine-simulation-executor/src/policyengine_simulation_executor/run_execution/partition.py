"""API v2's split of national calculations into parts, read by country.

The parts and the rules for splitting are tables in ``prebuilt_cache.partition``,
keyed by country and dataset kind. Nothing here names a country.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

# The tables live in prebuilt_cache, whose package imports no database code,
# so the run_simulation app's images can load them too. They are read as that
# module's attributes at each call.
from policyengine_simulation_executor.prebuilt_cache import (
    partition as segment_tables,
)

# Read here by the callers that imported it from this module before the tables.
from policyengine_simulation_executor.prebuilt_cache.partition import (
    US_REGION_GROUPS,
)

from .local_area_datasets import calculates_on_local_area_dataset

if TYPE_CHECKING:
    from policyengine_simulation_contract.run_contracts import (
        PlannedSimulationExecutionInput,
        SimulationExecutionInput,
    )

    from policyengine_simulation_executor.prebuilt_cache.partition import (
        DatasetKind,
    )

__all__ = [
    "DEFAULT_DATASET_KIND",
    "LOCAL_AREA_DATASET_KIND",
    "US_REGION_GROUPS",
    "country_has_segment_parts",
    "region_type_of_segment_code",
    "segment_dataset_kind",
    "segment_region_groups",
    "segment_region_groups_for_model",
    "segment_region_types",
    "should_segment_cliff_calculation",
    "should_segment_simulation",
]

DEFAULT_DATASET_KIND: DatasetKind = "default"
LOCAL_AREA_DATASET_KIND: DatasetKind = "local_area"


def segment_dataset_kind(simulation: SimulationExecutionInput) -> DatasetKind:
    """Return the kind of dataset ``simulation`` is calculated on, as the tables key it.

    ``local_area`` for a UK or nation run on the local-area dataset, and
    ``default`` for every other run. A simulation of any country but the UK
    is ``default`` without reading the installed bundle.
    """
    if calculates_on_local_area_dataset(simulation):
        return LOCAL_AREA_DATASET_KIND
    return DEFAULT_DATASET_KIND


def country_has_segment_parts(country: str) -> bool:
    """Return whether any dataset kind of ``country`` has parts."""
    return any(
        table_country == country.lower()
        for table_country, _ in segment_tables.SEGMENT_REGION_GROUPS
    )


def segment_region_groups(
    country: str, dataset_kind: DatasetKind = DEFAULT_DATASET_KIND
) -> list[list[str]] | None:
    """Return a mutable copy of the parts of ``country``'s runs on ``dataset_kind``.

    None when the table has no parts for them.
    """
    groups = segment_tables.SEGMENT_REGION_GROUPS.get((country.lower(), dataset_kind))
    if groups is None:
        return None
    return [list(group) for group in groups]


def segment_region_types(
    country: str, dataset_kind: DatasetKind = DEFAULT_DATASET_KIND
) -> tuple[tuple[str, ...], str | None] | None:
    """Return the region types parts of ``country`` on ``dataset_kind`` may hold.

    That is the codes' allowed types and the one type whose new regions join
    the last part (or None), as ``SEGMENT_REGION_TYPE`` lists them; None when
    the table has no entry for them.
    """
    return segment_tables.SEGMENT_REGION_TYPE.get((country.lower(), dataset_kind))


def region_type_of_segment_code(code: str) -> str | None:
    """Return a part code's region type: the text before its first ``/``, or None."""
    if "/" not in code:
        return None
    return code.split("/", 1)[0]


def segment_region_groups_for_model(
    country: str, model: object, dataset_kind: DatasetKind = DEFAULT_DATASET_KIND
) -> list[list[str]]:
    """Return the parts, retaining newly registered regions of the joining type.

    The static parts are measured for the certified dataset. A later model
    can register another region of the type that joins the last part (for
    the US, a state) before the parts are rebalanced; assigning it to the
    last part prevents silently omitting its households. Regions of any
    other type, or of any type when none joins, are left out.
    """
    groups = segment_region_groups(country, dataset_kind)
    region_types = segment_region_types(country, dataset_kind)
    if groups is None or region_types is None:
        msg = (
            f"API v2 has no national partition for {country!r} "
            f"on its {dataset_kind} dataset"
        )
        raise ValueError(msg)
    _, joining_type = region_types
    registry = getattr(model, "region_registry", None)
    if registry is None or joining_type is None:
        return groups
    registered = {
        region.code
        for region in registry.regions
        if getattr(region, "region_type", None) == joining_type
    }
    covered = {code for group in groups for code in group}
    groups[-1].extend(sorted(registered - covered))
    return groups


def should_segment_simulation(simulation: PlannedSimulationExecutionInput) -> bool:
    """Return whether this logical simulation is calculated in its country's parts."""
    if simulation.output_plan.requirements.include_cliff_impacts:
        return False
    return should_segment_cliff_calculation(simulation)


def _sets_unsplit_parameter(simulation: SimulationExecutionInput) -> bool:
    """Return whether the simulation's policy sets a parameter never split."""
    prefixes = segment_tables.UNSPLIT_POLICY_PREFIXES.get(
        simulation.geography.country, ()
    )
    if not prefixes:
        return False
    return any(name.startswith(prefixes) for name in simulation.policy)


def should_segment_cliff_calculation(
    simulation: PlannedSimulationExecutionInput,
) -> bool:
    """Return whether a cliff calculation of this simulation is calculated in parts.

    It is split exactly when the simulation's own run is: its country and
    dataset kind have parts, its region is the country's own code, it is not
    marked ``segmented: false``, and its policy sets no parameter under one of
    the country's never-split prefixes. Neither its cliff columns nor a
    labour-supply response prevents it, since each person's depend only on
    their own household's calculation. The cliff share is taken once from the
    merged rows (``cliff_results``), and a report recalculates its
    population-wide columns over them (``aggregation``).

    The dataset kind is read last, since for a UK simulation it reads the
    installed bundle.
    """
    country = simulation.geography.country
    if not country_has_segment_parts(country):
        return False
    if simulation.geography.region.strip().lower() != country:
        return False
    if simulation.options.get("segmented") is False:
        return False
    if _sets_unsplit_parameter(simulation):
        return False
    return segment_region_groups(country, segment_dataset_kind(simulation)) is not None
