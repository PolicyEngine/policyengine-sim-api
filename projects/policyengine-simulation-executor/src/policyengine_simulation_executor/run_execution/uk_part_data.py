"""What a part of a split UK-wide run needs from its dataset.

A part calculates only its own households (``segmentation._scoped_simulation``),
so before it is simulated its loaded dataset, which still holds every
household, must carry what policyengine-uk would otherwise take from the
households simulated:

- On every household, a positive UK total of each key
  ``policyengine_uk.utils.uk_totals`` lists (corporate sector wealth and
  consumption). policyengine-uk 3.0.1's ``shareholding``,
  ``consumption_share`` and ``carbon_tax`` divide by these totals, and, on a
  household whose total is 0, by the weighted total of the households
  simulated, which in a part is the part's own. On the 2026-11-07 release,
  which carries none, Wales calculated alone took £36.2bn of business rates
  for 2026, against £1.57bn in a UK-wide run.
- For a part that names regions (``region/<NAME>``, the parts of the UK-wide
  dataset), one of the UK's 12 regions on every household: a household of any
  other ``region`` value would be in no part.

A whole run sums its own households, which are all of them, and a group of
regions requested as it is, such as a group of nations, keeps the model's
behaviour, so neither is checked.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import numpy as np

from policyengine_simulation_executor.region_resolution import (
    UK_REGION_CODE_PREFIX,
    UK_REGION_NAMES,
)
from policyengine_simulation_executor.uk_local_authority_metadata import (
    uk_household_frame,
)

from .output_planning import plans_segment_part_columns

if TYPE_CHECKING:
    import pandas as pd
    from policyengine_simulation_contract.run_contracts import (
        PlannedSimulationExecutionInput,
    )

# How many of the values outside the 12 regions an error names.
_NAMED_REGION_VALUES = 5


def require_uk_part_data(
    simulation: PlannedSimulationExecutionInput,
    dataset: object,
    *,
    dataset_name: str,
) -> None:
    """Refuse to calculate a part of a UK-wide run on data it would get wrong.

    ``dataset`` is the part's loaded dataset, before its households are
    filtered. Raises ``ValueError`` naming ``dataset_name`` when a household
    carries no UK total of a key, or, for a part that names regions, when a
    household's ``region`` is none of the 12. Returns without reading
    ``dataset`` for any simulation other than a UK part: a UK simulation with
    a region group whose output plan stores the part columns
    (``segment_part_output_plan``).
    """
    region_group = simulation.options.get("region_group")
    if (
        simulation.geography.country != "uk"
        or not isinstance(region_group, (list, tuple))
        or not region_group
        or not plans_segment_part_columns(simulation.output_plan)
    ):
        return
    household = uk_household_frame(dataset)
    _require_uk_totals(household, dataset_name)
    if any(str(code).startswith(UK_REGION_CODE_PREFIX) for code in region_group):
        _require_a_region_for_every_household(household, dataset_name)


def _require_uk_totals(household: pd.DataFrame, dataset_name: str) -> None:
    """Require a positive carried UK total of each key on every household.

    A key's carried total is the sum of its components' ``uk_total_*``
    columns, 0 for a column the table lacks, as policyengine-uk sums them
    (``carried_uk_total``).
    """
    from policyengine_uk.utils.uk_totals import (
        KEYS,
        components,
        total_name,
    )

    for key in KEYS:
        carried = np.zeros(len(household))
        for component in components(key):
            column = total_name(component)
            if column in household:
                carried = carried + household[column].to_numpy(dtype=float)
        # NaN is not positive, so it counts as carrying no total, as in the model.
        households_without = int(np.count_nonzero(~(carried > 0)))
        if households_without:
            msg = (
                f"UK dataset {dataset_name!r} carries no UK total of {key} for "
                f"{households_without} of its {len(household)} households, so a "
                "part of a UK-wide run on it would share out the total of its own "
                "households only (policyengine_uk.utils.uk_totals)"
            )
            raise ValueError(msg)


def _require_a_region_for_every_household(
    household: pd.DataFrame, dataset_name: str
) -> None:
    """Require one of the UK's 12 regions as every household's ``region``.

    Values are read as .py's row filter matches them: text, or bytes decoded.
    """
    if "region" not in household:
        msg = (
            f"UK dataset {dataset_name!r} has no region column, which the parts "
            "of a UK-wide run on it keep their households by"
        )
        raise ValueError(msg)
    regions = [
        value.decode() if isinstance(value, bytes) else str(value)
        for value in household["region"].tolist()
    ]
    outside = [region for region in regions if region not in UK_REGION_NAMES]
    if outside:
        values = sorted(set(outside))
        named = ", ".join(repr(value) for value in values[:_NAMED_REGION_VALUES])
        noun = "household" if len(outside) == 1 else "households"
        msg = (
            f"UK dataset {dataset_name!r} has {len(outside)} {noun} whose region is "
            f"none of the UK's 12 regions ({named}), which no part of a UK-wide "
            "run would hold"
        )
        raise ValueError(msg)
