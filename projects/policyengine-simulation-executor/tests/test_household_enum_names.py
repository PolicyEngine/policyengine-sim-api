"""Tests that a household calculation returns enum values as member names.

The household function reads every value with ``decode_enums=True``, so
policyengine-core returns an enum variable's values as a text array of member
names, as policyengine-uk's ``Simulation`` already does for every read outside
a calculation. The function writes those names as it writes a ``str`` value.
The first tests use a stand-in country model; the last ones calculate with the
installed UK model.
"""

from __future__ import annotations

from types import SimpleNamespace
from uuid import UUID

import numpy as np
from policyengine_core.enums import Enum
from policyengine_simulation_contract.household_execution import (
    HouseholdExecutionRequest,
    HouseholdExecutionResult,
    HouseholdWorkerIdentity,
)
from policyengine_simulation_executor.household_calculation import (
    CountryHouseholdModel,
    HouseholdCalculationDependencies,
    calculate_household,
    installed_household_bundle,
)
from policyengine_simulation_executor.household_inputs import (
    HouseholdEntity,
    HouseholdModelMetadata,
    HouseholdVariable,
)

CALCULATION_ID = UUID("00000000-0000-4000-8000-0000000000e1")
YEAR = "2026"


def _worker(country: str) -> HouseholdWorkerIdentity:
    return HouseholdWorkerIdentity(
        application_name="policyengine-simulation-v2-py6-25-2",
        function_name=f"calculate_household_{country}",
    )


def _request(country: str, household: dict) -> HouseholdExecutionRequest:
    return HouseholdExecutionRequest.model_validate(
        {
            "calculation_id": CALCULATION_ID,
            "country": country,
            "year": YEAR,
            "household": household,
            "policy": {"parameters": {}},
            "bundle": installed_household_bundle(country).model_dump(mode="json"),
        }
    )


def _with_three_point_axis(household: dict, variable_name: str, maximum: int) -> dict:
    """Return ``household`` with an axis of 3 points from 0 to ``maximum``."""
    axis = {"name": variable_name, "count": 3, "min": 0, "max": maximum, "period": YEAR}
    return {**household, "axes": [[axis]]}


# A stand-in country model with one enum variable, ``tenure_type``, on the
# household. Its simulation answers every read with the array the test gives,
# and records the keyword arguments each read passes.


STAND_IN_VALUE_TYPES = {"age": int, "net_income": float, "tenure_type": Enum}


class StandInPopulation:
    def __init__(self, entity_ids: list[str], count: int) -> None:
        self.entity_ids = entity_ids
        self.count = count

    def get_index(self, entity_id: str) -> int:
        return self.entity_ids.index(entity_id)


class StandInSystem:
    def __init__(self) -> None:
        self.variables = {
            name: self.get_variable(name) for name in STAND_IN_VALUE_TYPES
        }
        self.entities = [
            SimpleNamespace(key="person", plural="people"),
            SimpleNamespace(
                key="household",
                plural="households",
                roles=[SimpleNamespace(key="member", plural="members")],
            ),
        ]

    def get_variable(self, name: str) -> SimpleNamespace:
        return SimpleNamespace(value_type=STAND_IN_VALUE_TYPES[name])


def _stand_in_simulation_type(
    results: dict[str, np.ndarray],
    *,
    axis_points: int = 1,
    reads: list[tuple[str, dict[str, object]]] | None = None,
) -> type:
    """Return a stand-in ``Simulation`` type answering each read from ``results``.

    Each read appends the variable's name and the call's keyword arguments to
    ``reads``, when given.
    """

    class StandInSimulation:
        tax_benefit_system = StandInSystem()

        def __init__(self, *, situation: dict, **_options: object) -> None:
            people = list(situation["people"])
            households = list(situation["households"])
            self.populations = {
                "people": StandInPopulation(people, len(people) * axis_points),
                "households": StandInPopulation(
                    households, len(households) * axis_points
                ),
            }

        def get_population(self, plural: str) -> StandInPopulation:
            return self.populations[plural]

        def calculate(
            self, variable_name: str, period: object, **keywords: object
        ) -> np.ndarray:
            if reads is not None:
                reads.append((variable_name, keywords))
            return results[variable_name]

    return StandInSimulation


def _stand_in_model(simulation_type: type) -> CountryHouseholdModel:
    metadata = HouseholdModelMetadata(
        variables={
            name: HouseholdVariable(
                name,
                "person" if name == "age" else "household",
                "year",
                is_input=name == "age",
                default_value=None,
            )
            for name in STAND_IN_VALUE_TYPES
        },
        entities={
            "person": HouseholdEntity("person", "people", frozenset()),
            "household": HouseholdEntity(
                "household", "households", frozenset({"members"})
            ),
        },
        parameters=frozenset(),
    )
    return CountryHouseholdModel(
        country="uk",
        simulation_type=simulation_type,
        tax_benefit_system=simulation_type.tax_benefit_system,
        metadata=metadata,
    )


def _calculate_with_stand_in(simulation_type: type, household: dict):
    model = _stand_in_model(simulation_type)
    return calculate_household(
        _request("uk", household),
        worker=_worker("uk"),
        dependencies=HouseholdCalculationDependencies(
            model_loader=lambda _country: model
        ),
    )


STAND_IN_HOUSEHOLD = {
    "people": {"you": {"age": {YEAR: 30}}},
    "households": {
        "home": {
            "members": ["you"],
            "net_income": {YEAR: None},
            "tenure_type": {YEAR: None},
        }
    },
}


def test_every_value_is_read_with_decode_enums() -> None:
    reads_without_axes: list[tuple[str, dict[str, object]]] = []
    reads_with_axes: list[tuple[str, dict[str, object]]] = []
    tenure_names = np.array(["RENT_PRIVATELY", "OWNED_OUTRIGHT", "RENT_PRIVATELY"])

    without_axes = _calculate_with_stand_in(
        _stand_in_simulation_type(
            {
                "net_income": np.array([1.0]),
                "tenure_type": np.array(["RENT_PRIVATELY"]),
            },
            reads=reads_without_axes,
        ),
        STAND_IN_HOUSEHOLD,
    )
    with_axes = _calculate_with_stand_in(
        _stand_in_simulation_type(
            {
                "age": np.array([0, 1, 2]),
                "net_income": np.array([1.0, 2.0, 3.0]),
                "tenure_type": tenure_names,
            },
            axis_points=3,
            reads=reads_with_axes,
        ),
        _with_three_point_axis(STAND_IN_HOUSEHOLD, "age", 2),
    )

    assert isinstance(without_axes, HouseholdExecutionResult), without_axes
    assert isinstance(with_axes, HouseholdExecutionResult), with_axes
    # Without axes only the values the request left null are read; with axes
    # every value of a known variable is.
    assert reads_without_axes == [
        ("net_income", {"decode_enums": True}),
        ("tenure_type", {"decode_enums": True}),
    ]
    assert reads_with_axes == [
        ("age", {"decode_enums": True}),
        ("net_income", {"decode_enums": True}),
        ("tenure_type", {"decode_enums": True}),
    ]


def test_a_text_enum_result_is_written_as_names_without_and_with_axes() -> None:
    # The stand-in returns names whatever the call passes, as policyengine-uk
    # 3.0.1 does for every read outside a calculation.
    tenure_names = ["RENT_PRIVATELY", "OWNED_OUTRIGHT", "RENT_FROM_COUNCIL"]

    without_axes = _calculate_with_stand_in(
        _stand_in_simulation_type(
            {
                "net_income": np.array([1.0]),
                "tenure_type": np.array(["OWNED_OUTRIGHT"]),
            }
        ),
        STAND_IN_HOUSEHOLD,
    )
    with_axes = _calculate_with_stand_in(
        _stand_in_simulation_type(
            {
                "age": np.array([0, 1, 2]),
                "net_income": np.array([1.0, 2.0, 3.0]),
                "tenure_type": np.array(tenure_names),
            },
            axis_points=3,
        ),
        _with_three_point_axis(STAND_IN_HOUSEHOLD, "age", 2),
    )

    assert isinstance(without_axes, HouseholdExecutionResult), without_axes
    assert isinstance(with_axes, HouseholdExecutionResult), with_axes
    home = without_axes.output.household.to_situation()["households"]["home"]
    assert home["tenure_type"] == {YEAR: "OWNED_OUTRIGHT"}
    assert without_axes.output.warnings == ()
    home = with_axes.output.household.to_situation()["households"]["home"]
    assert home["tenure_type"] == {YEAR: tenure_names}
    assert with_axes.output.warnings == ()


# The installed UK model. ``tenure_type`` is a household variable whose
# default is RENT_PRIVATELY.

UK_SINGLE_WITH_TENURE = {
    "people": {"you": {"age": {YEAR: 40}, "employment_income": {YEAR: 30_000}}},
    "benunits": {"your benefit unit": {"members": ["you"]}},
    "households": {
        "your household": {
            "members": ["you"],
            "household_net_income": {YEAR: None},
            "tenure_type": {YEAR: None},
        }
    },
}


def _calculate_uk(household: dict) -> HouseholdExecutionResult:
    outcome = calculate_household(
        _request("uk", household),
        worker=_worker("uk"),
        dependencies=HouseholdCalculationDependencies(),
    )
    assert isinstance(outcome, HouseholdExecutionResult), outcome
    return outcome


def test_uk_enum_values_are_names_without_and_with_axes() -> None:
    without_axes = _calculate_uk(UK_SINGLE_WITH_TENURE)
    with_axes = _calculate_uk(
        _with_three_point_axis(UK_SINGLE_WITH_TENURE, "employment_income", 60_000)
    )

    household = without_axes.output.household.to_situation()["households"][
        "your household"
    ]
    assert household["tenure_type"] == {YEAR: "RENT_PRIVATELY"}
    assert without_axes.output.warnings == ()
    household = with_axes.output.household.to_situation()["households"][
        "your household"
    ]
    assert household["tenure_type"] == {YEAR: ["RENT_PRIVATELY"] * 3}
    assert with_axes.output.warnings == ()


def test_uk_enum_code_outside_the_enum_is_unknown_with_axes() -> None:
    # policyengine-core accepts a number as an enum input without checking it
    # against the enum's codes, and names a code outside them "unknown".
    household = {
        **UK_SINGLE_WITH_TENURE,
        "households": {
            "your household": {
                **UK_SINGLE_WITH_TENURE["households"]["your household"],
                "tenure_type": {YEAR: 99},
            }
        },
    }

    outcome = _calculate_uk(
        _with_three_point_axis(household, "employment_income", 60_000)
    )

    situation = outcome.output.household.to_situation()
    household = situation["households"]["your household"]
    assert household["tenure_type"] == {YEAR: ["unknown"] * 3}
    assert outcome.output.warnings == ()
