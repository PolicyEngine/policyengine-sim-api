"""What a part of a split UK-wide run needs from its dataset.

A part calculates only its own households (``segmentation._scoped_simulation``),
and the report calculates the population-wide household columns again over
the merged parts (``aggregation._with_uk_population_columns_recalculated``).
So before a part is simulated, its loaded dataset, which still holds every
household, must carry what policyengine-uk 3.0.1 would otherwise take from
the households simulated, and what the merge relies on:

- On every household, a positive UK total of each key
  ``policyengine_uk.utils.uk_totals`` lists (corporate sector wealth and
  consumption). ``shareholding``, ``consumption_share`` and ``carbon_tax``
  divide by these totals, and, on a household whose total is 0, by the
  weighted total of the households simulated, which in a part is the part's
  own. On the 2026-11-07 release, which carries none, Wales calculated alone
  took £36.2bn of business rates for 2026, against £1.57bn in a UK-wide run.
- Stored person columns ``attends_private_school`` and
  ``months_since_last_birthday``, whose formulas place each person within
  everyone simulated.
- Households listed in ascending ``household_id``: the model ranks a whole
  run's households in the order the data lists them, and the report ranks
  the merged households in ascending ``household_id``.
- For a part that names regions (``region/<NAME>``, the parts of the UK-wide
  dataset), one of the UK's 12 regions on every household; for a part that
  names constituencies, a constituency .py registers on every household. The
  parts hold every region, and every registered constituency, so a household
  of any other value would be in no part.

A whole run sums its own households, which are all of them, and a group of
regions requested as it is, such as a group of nations, keeps the model's
behaviour, so neither is checked.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import numpy as np

from policyengine_simulation_executor.region_resolution import (
    UK_REGION_CODE_PREFIX,
    UK_REGION_NAMES,
)
from policyengine_simulation_executor.uk_local_authority_metadata import (
    uk_entity_frame,
)

from .output_planning import plans_segment_part_columns

if TYPE_CHECKING:
    import pandas as pd
    from policyengine_simulation_contract.run_contracts import (
        PlannedSimulationExecutionInput,
    )

# Person columns whose policyengine-uk 3.0.1 formulas place each person within
# everyone simulated, so a part gets the whole run's values only when the data
# stores them.
UK_PART_STORED_PERSON_COLUMNS = ("attends_private_school", "months_since_last_birthday")
_CONSTITUENCY_CODE_PREFIX = "constituency/"
# The household column .py filters a constituency by.
_CONSTITUENCY_COLUMN = "constituency_code_oa"
# How many of the values outside the parts an error names.
_NAMED_VALUES = 5


def require_uk_part_data(
    simulation: PlannedSimulationExecutionInput,
    dataset: object,
    *,
    dataset_name: str,
    country_module: Any,  # noqa: ANN401  # .py's country module, as simulation_runtime loads it
) -> None:
    """Refuse to calculate a part of a UK-wide run on data it would get wrong.

    ``dataset`` is the part's loaded dataset, before its households are
    filtered, and ``country_module`` .py's UK module, whose model registers
    the constituencies. Raises ``ValueError`` naming ``dataset_name`` when the
    data lacks anything the module docstring lists. Returns without reading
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
    household = uk_entity_frame(dataset, "household")
    _require_uk_totals(household, dataset_name)
    _require_stored_person_columns(uk_entity_frame(dataset, "person"), dataset_name)
    _require_households_in_id_order(household, dataset_name)
    codes = [str(code) for code in region_group]
    if any(code.startswith(UK_REGION_CODE_PREFIX) for code in codes):
        _require_every_household_in(
            household, "region", sorted(UK_REGION_NAMES), dataset_name
        )
    if any(code.startswith(_CONSTITUENCY_CODE_PREFIX) for code in codes):
        registered = [
            str(region.code).removeprefix(_CONSTITUENCY_CODE_PREFIX)
            for region in country_module.model.region_registry.get_by_type(
                "constituency"
            )
        ]
        _require_every_household_in(
            household, _CONSTITUENCY_COLUMN, registered, dataset_name
        )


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


def _require_stored_person_columns(person: pd.DataFrame, dataset_name: str) -> None:
    for column in UK_PART_STORED_PERSON_COLUMNS:
        if column not in person:
            msg = (
                f"UK dataset {dataset_name!r} has no {column} column, which "
                "policyengine-uk calculates over every person simulated, so a "
                "part of a UK-wide run on it would place its people among its "
                "own only"
            )
            raise ValueError(msg)


def _require_households_in_id_order(household: pd.DataFrame, dataset_name: str) -> None:
    identifiers = household["household_id"].to_numpy()
    if len(identifiers) > 1 and not bool(np.all(identifiers[1:] > identifiers[:-1])):
        msg = (
            f"UK dataset {dataset_name!r} does not list its households in "
            "ascending household_id, the order the report ranks the merged "
            "parts' households in"
        )
        raise ValueError(msg)


def _require_every_household_in(
    household: pd.DataFrame,
    column: str,
    allowed: list[str],
    dataset_name: str,
) -> None:
    """Require every household's ``column`` to be one of ``allowed``.

    Values are read as .py's row filter matches them: text, or bytes decoded.
    """
    if column not in household:
        msg = (
            f"UK dataset {dataset_name!r} has no {column} column, which the parts "
            "of a UK-wide run on it keep their households by"
        )
        raise ValueError(msg)
    allowed_values = set(allowed)
    values = [
        value.decode() if isinstance(value, bytes) else str(value)
        for value in household[column].tolist()
    ]
    outside = [value for value in values if value not in allowed_values]
    if outside:
        named = ", ".join(repr(value) for value in sorted(set(outside))[:_NAMED_VALUES])
        noun = "household" if len(outside) == 1 else "households"
        msg = (
            f"UK dataset {dataset_name!r} has {len(outside)} {noun} whose "
            f"{column} is none of the parts' ({named}), so no part of a UK-wide "
            "run would hold them"
        )
        raise ValueError(msg)
