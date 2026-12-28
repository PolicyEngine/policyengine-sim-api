"""Tests for household input preparation, ported from the Public API."""

from __future__ import annotations

from copy import copy
from datetime import date
from types import SimpleNamespace
from uuid import UUID

import numpy as np
from policyengine_core.parameters import ParameterNode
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
    add_missing_variables,
    assign_request_year,
    drop_deprecated_inputs,
    find_unrecognized_household_inputs,
    find_unrecognized_policy_inputs,
    list_moved_inputs,
    requested_computations,
    unrecognized_inputs_message,
)


def _metadata() -> HouseholdModelMetadata:
    variables = [
        HouseholdVariable("age", "person", "year", is_input=True, default_value=40),
        HouseholdVariable(
            "employment_income", "person", "year", is_input=True, default_value=0
        ),
        HouseholdVariable(
            "is_blind", "person", "eternity", is_input=True, default_value=False
        ),
        HouseholdVariable("name", "person", "year", is_input=True, default_value=None),
        HouseholdVariable(
            "birth_date", "person", "eternity", is_input=True, default_value=None
        ),
        HouseholdVariable(
            "monthly_rent", "household", "month", is_input=True, default_value=0
        ),
        HouseholdVariable(
            "state_name", "household", "year", is_input=True, default_value="CA"
        ),
        HouseholdVariable(
            "household_net_income",
            "household",
            "year",
            is_input=False,
            default_value=0,
        ),
        HouseholdVariable(
            "daily_amount", "household", "day", is_input=True, default_value=0
        ),
    ]
    return HouseholdModelMetadata(
        variables={variable.name: variable for variable in variables},
        entities={
            "person": HouseholdEntity("person", "people", frozenset()),
            "household": HouseholdEntity(
                "household", "households", frozenset({"members"})
            ),
        },
        parameters=frozenset({"gov.tax.rate", "gov.tax.brackets[0].rate"}),
    )


def _situation() -> dict:
    # People are named by record ID, as v2 households name them.
    return {
        "people": {"person-1": {"age": {"2025": 30}}, "person-2": {}},
        "households": {"household-1": {"members": ["person-1", "person-2"]}},
    }


def test_full_calculations_save_blank_inputs_for_the_answer() -> None:
    situation = _situation()

    defaults = add_missing_variables(situation, _metadata(), year="2025")

    assert situation == {
        "people": {
            "person-1": {
                "age": {"2025": 30},
                "name": {"2025": None},
                "birth_date": {"2025": None},
            },
            "person-2": {"name": {"2025": None}, "birth_date": {"2025": None}},
        },
        "households": {
            "household-1": {
                "members": ["person-1", "person-2"],
                "household_net_income": {"2025": None},
            }
        },
    }
    assert defaults == {
        ("people", "person-2", "age", "2025"): 40,
        ("people", "person-1", "employment_income", "2025"): 0,
        ("people", "person-2", "employment_income", "2025"): 0,
        ("people", "person-1", "is_blind", "2025"): False,
        ("people", "person-2", "is_blind", "2025"): False,
        ("households", "household-1", "monthly_rent", "2025"): 0,
        ("households", "household-1", "state_name", "2025"): "CA",
    }


def test_the_year_never_comes_from_a_person_named_you() -> None:
    # The Public API takes the first period of the age of a person named
    # "you"; a v2 request names its year instead.
    situation = {
        "people": {"you": {"age": {"2027": 30}}},
        "households": {"home": {"members": ["you"]}},
    }

    defaults = add_missing_variables(situation, _metadata(), year="2025")

    assert "employment_income" not in situation["people"]["you"]
    assert defaults["people", "you", "employment_income", "2025"] == 0
    assert situation["households"]["home"]["household_net_income"] == {"2025": None}


def test_axes_and_values_without_a_period_are_for_the_request_year() -> None:
    # The country model would put them in its own default year (2024 for the
    # US, 2025 for the UK), not the year the request calculates.
    situation = {
        "people": {
            "person-1": {"age": 30, "employment_income": {"2024": 1}},
            "person-2": {"is_blind": None},
        },
        "households": {
            "household-1": {"members": ["person-1", "person-2"], "state_name": "TX"}
        },
        "axes": [
            [
                {"name": "employment_income", "count": 2, "min": 0, "max": 1},
                {"name": "age", "count": 2, "min": 0, "max": 1, "period": "2024"},
            ],
            [{"name": "rent", "count": 2, "min": 0, "max": 1, "period": None}],
        ],
    }

    assign_request_year(situation, year="2025")

    assert situation == {
        "people": {
            "person-1": {"age": {"2025": 30}, "employment_income": {"2024": 1}},
            "person-2": {"is_blind": {"2025": None}},
        },
        # The membership list stays a list beside the group's own value.
        "households": {
            "household-1": {
                "members": ["person-1", "person-2"],
                "state_name": {"2025": "TX"},
            }
        },
        "axes": [
            [
                {
                    "name": "employment_income",
                    "count": 2,
                    "min": 0,
                    "max": 1,
                    "period": "2025",
                },
                {"name": "age", "count": 2, "min": 0, "max": 1, "period": "2024"},
            ],
            [{"name": "rent", "count": 2, "min": 0, "max": 1, "period": "2025"}],
        ],
    }


def test_deprecated_inputs_are_dropped_with_public_api_warnings() -> None:
    situation = {
        "people": {"you": {"age": {"2026": 30}, "medical_out_of_pocket_expenses": 5}},
        "axes": [
            [{"name": "uc_has_limited_capability_for_work", "count": 2}],
            [{"name": "employment_income", "count": 2}],
        ],
    }

    result = drop_deprecated_inputs(situation)

    assert result.household == {
        "people": {"you": {"age": {"2026": 30}}},
        "axes": [[{"name": "employment_income", "count": 2}]],
    }
    assert "medical_out_of_pocket_expenses" in situation["people"]["you"]
    assert [warning.message for warning in result.warnings] == [
        "Input `medical_out_of_pocket_expenses` on `people/you` is deprecated and "
        "was ignored for this calculation. Removed in policyengine-us 1.673.0. "
        "Migrate non-premium spending to `other_medical_expenses` and premium "
        "spending to `health_insurance_premiums`.",
        "Input `uc_has_limited_capability_for_work` on `axes[0][0].name` is "
        "deprecated and was ignored for this calculation. Removed in "
        "policyengine-uk 2.129.0. Set `uc_limited_capability_for_work` instead.",
    ]


def test_axes_left_empty_by_deprecated_inputs_are_removed() -> None:
    situation = {
        "people": {"you": {}},
        "axes": [[{"name": "medical_out_of_pocket_expenses", "count": 2}]],
    }

    assert "axes" not in drop_deprecated_inputs(situation).household


def test_unrecognized_household_inputs_use_public_api_types_and_messages() -> None:
    situation = {
        "people": {
            "you": {"age": {"2026": 30}, "not_a_variable": 1, "state_name": "CA"}
        },
        "households": {"home": {"members": ["you"]}},
        "pets": {"rex": {}},
        "axes": [[{"name": "unknown_axis", "count": 2}]],
    }

    errors = find_unrecognized_household_inputs(situation, _metadata())

    assert [error.model_dump(mode="json") for error in errors] == [
        {
            "type": "household_variable",
            "name": "not_a_variable",
            "path": "household.people.you.not_a_variable",
            "message": (
                "Unrecognized household variable `not_a_variable` at "
                "`household.people.you.not_a_variable`."
            ),
        },
        {
            "type": "household_variable_wrong_entity",
            "name": "state_name",
            "path": "household.people.you.state_name",
            "message": (
                "Household variable `state_name` belongs on `households`, not "
                "`people`, at `household.people.you.state_name`."
            ),
            "expected_entity_plural": "households",
            "actual_entity_plural": "people",
        },
        {
            "type": "household_entity",
            "name": "pets",
            "path": "household.pets",
            "message": (
                "Unrecognized household entity group `pets` at `household.pets`."
            ),
        },
        {
            "type": "household_axis_variable",
            "name": "unknown_axis",
            "path": "household.axes[0][0].name",
            "message": (
                "Unrecognized household axis variable `unknown_axis` at "
                "`household.axes[0][0].name`."
            ),
        },
    ]
    assert unrecognized_inputs_message(errors[:1]) == (
        "Unrecognized calculate input(s): Unrecognized household variable "
        "`not_a_variable` at `household.people.you.not_a_variable`."
    )


def test_unrecognized_policy_parameters_are_reported_by_path() -> None:
    errors = find_unrecognized_policy_inputs(
        {"gov.tax.rate": {}, "gov.tax.brackets[0].rate": {}, "gov.missing": {}},
        _metadata(),
    )

    assert [error.model_dump(mode="json") for error in errors] == [
        {
            "type": "policy_parameter",
            "name": "gov.missing",
            "path": "policy.gov.missing",
            "message": "Unrecognized policy parameter `gov.missing` at "
            "`policy.gov.missing`.",
        }
    ]


def test_deprecated_inputs_leave_the_callers_household_unchanged() -> None:
    situation = {"people": {"you": {"medical_out_of_pocket_expenses": 5}}}

    result = drop_deprecated_inputs(situation)

    assert result.household == {"people": {"you": {}}}
    assert situation == {"people": {"you": {"medical_out_of_pocket_expenses": 5}}}


def test_a_household_without_deprecated_inputs_keeps_its_axes() -> None:
    situation = {
        "people": {"you": {}},
        "axes": [[{"name": "employment_income", "count": 2}]],
    }

    result = drop_deprecated_inputs(situation)

    assert result.household == situation
    assert result.warnings == ()


def test_requested_computations_are_the_null_values_without_axes() -> None:
    situation = {
        "people": {"you": {"age": {"2026": 30}, "employment_income": {"2026": None}}},
        "households": {
            "home": {"members": ["you"], "household_net_income": {"2026": None}}
        },
    }

    assert requested_computations(situation, include_provided_values=False) == [
        ("people", "you", "employment_income", "2026"),
        ("households", "home", "household_net_income", "2026"),
    ]


def test_requested_computations_with_axes_cover_every_known_variable() -> None:
    situation = {
        "people": {"you": {"age": {"2026": 30}, "unknown": {"2026": 1}}},
        "households": {"home": {"members": ["you"]}},
        "axes": [[{"name": "age", "count": 2, "min": 0, "max": 1}]],
    }

    assert requested_computations(
        situation,
        include_provided_values=True,
        variable_names={"age", "employment_income"},
    ) == [("people", "you", "age", "2026")]


def test_metadata_is_read_from_a_tax_benefit_system() -> None:
    class Enum:
        pass

    class Level:
        name = "LOW"

    person = SimpleNamespace(key="person", plural="people", is_person=True)
    household = SimpleNamespace(
        key="household",
        plural="households",
        is_person=False,
        roles=[SimpleNamespace(plural="members"), SimpleNamespace(plural=None)],
    )

    def variable(name, entity, value_type, default_value, *, is_input=True):
        return SimpleNamespace(
            entity=entity,
            definition_period="year",
            value_type=value_type,
            default_value=default_value,
            is_input_variable=lambda: is_input,
        )

    parameters = SimpleNamespace(
        get_descendants=lambda: [
            SimpleNamespace(name="gov.tax.rate"),
            SimpleNamespace(name="calibration.factor"),
        ]
    )
    system = SimpleNamespace(
        entities=[person, household],
        variables={
            "age": variable("age", person, int, 40),
            "level": variable("level", household, Enum, Level()),
            "label": variable("label", household, str, "x"),
            "start": variable("start", person, date, date(2020, 1, 1)),
            "net_income": variable("net_income", household, float, 0.0, is_input=False),
        },
        parameters=parameters,
    )

    metadata = HouseholdModelMetadata.from_tax_benefit_system(system)

    assert metadata.entities["household"] == HouseholdEntity(
        "household", "households", frozenset({"members"})
    )
    assert metadata.entities["person"].role_plurals == frozenset()
    assert [
        (item.name, item.entity, item.default_value, item.is_input)
        for item in metadata.variables.values()
    ] == [
        ("age", "person", 40, True),
        ("level", "household", "LOW", True),
        ("label", "household", None, True),
        ("start", "person", None, True),
        ("net_income", "household", 0.0, False),
    ]
    assert metadata.parameters == frozenset({"gov.tax.rate"})


# A stand-in country model that moves pay to another input after it has listed
# its inputs, as the US model does.


MOVED_PAY_VARIABLES = ("age", "pay", "pay_before_change", "marginal_tax_rate")


class SimulationMovingPay:
    tax_benefit_system = SimpleNamespace(
        variables={
            name: SimpleNamespace(value_type=float) for name in MOVED_PAY_VARIABLES
        },
        entities=[SimpleNamespace(key="person", plural="people")],
        parameters=ParameterNode(
            data={"rate": {"values": {"2020-01-01": {"value": 0.2}}}}
        ),
        get_variable=lambda _name: SimpleNamespace(value_type=float),
    )
    built: list[SimulationMovingPay]

    def __init__(self, *, situation: dict, reform: dict | None = None) -> None:
        person = situation["people"]["you"]
        axis = situation["axes"][0][0] if "axes" in situation else None
        pay = (
            np.linspace(axis["min"], axis["max"], axis["count"])
            if axis
            else np.array([person["pay"]["2026"]])
        )
        self.rate = reform["rate"]["2026-01-01.2100-12-31"] if reform else 0.2
        self.inputs = {"age": np.full(len(pay), person["age"]["2026"]), "pay": pay}
        self.input_variables = list(self.inputs)
        self.early_branch = copy(self)
        self.inputs = {"age": self.inputs["age"], "pay_before_change": pay}
        self.built.append(self)

    def get_input_variables(self, *, include_computed_variables: bool) -> list[str]:
        return list(self.input_variables if include_computed_variables else self.inputs)

    def get_population(self, _plural: str) -> SimpleNamespace:
        return SimpleNamespace(
            get_index=lambda _entity_id: 0, count=len(self.inputs["age"])
        )

    def calculate(
        self, name: str, _period: object, *, decode_enums: bool
    ) -> np.ndarray:
        if name != "marginal_tax_rate":
            return self.inputs.get(name, self.inputs["pay_before_change"])
        # The rate is worked out in a branch that keeps only the listed inputs.
        branch = copy(self)
        kept = {
            name: value
            for name, value in branch.inputs.items()
            if name in branch.input_variables
        }
        pay = kept.get("pay_before_change", np.zeros(len(self.inputs["age"])))
        return np.where(pay > 10_000, self.rate, 0.0)


def _calculate_with_stand_in(
    simulation_type: type[SimulationMovingPay | SimulationWithReformedCredit],
    household: dict,
    **overrides: object,
) -> dict:
    """Return the person's values from a stand-in model's calculation."""
    system = simulation_type.tax_benefit_system
    model = CountryHouseholdModel(
        country="uk",
        simulation_type=simulation_type,  # pyright: ignore[reportArgumentType]
        tax_benefit_system=system,  # pyright: ignore[reportArgumentType]
        metadata=HouseholdModelMetadata(
            variables={
                name: HouseholdVariable(
                    name,
                    "person",
                    "year",
                    is_input=name != "marginal_tax_rate",
                    default_value=0,
                )
                for name in system.variables
            },
            entities={"person": HouseholdEntity("person", "people", frozenset())},
            parameters=frozenset({"rate"}),
        ),
    )
    outcome = calculate_household(
        HouseholdExecutionRequest.model_validate(
            {
                "calculation_id": UUID("00000000-0000-4000-8000-0000000000d1"),
                "country": "uk",
                "year": "2026",
                "household": household,
                "policy": {"parameters": {}},
                "bundle": installed_household_bundle("uk").model_dump(mode="json"),
                **overrides,
            }
        ),
        worker=HouseholdWorkerIdentity(
            application_name="policyengine-simulation-v2-py6-25-3",
            function_name="calculate_household_uk",
        ),
        dependencies=HouseholdCalculationDependencies(
            model_loader=lambda _country: model
        ),
    )
    assert isinstance(outcome, HouseholdExecutionResult), outcome
    return outcome.output.household.to_situation()["people"]["you"]


def _calculate_moving_pay(
    *, pay: int | None = 30_000, axes: list | None = None, policy: dict | None = None
) -> tuple[SimulationMovingPay, object]:
    """List one variable to calculate, without asking for the missing ones."""
    SimulationMovingPay.built = []
    household = {"people": {"you": {"age": {"2026": 40}, "pay": {"2026": pay}}}}
    if axes:
        household["axes"] = axes
    person = _calculate_with_stand_in(
        SimulationMovingPay,
        household,
        policy={"parameters": policy or {}},
        variables=["marginal_tax_rate"],
    )
    (simulation,) = SimulationMovingPay.built
    return simulation, person["marginal_tax_rate"]["2026"]


def test_marginal_rate_counts_pay_that_the_model_moved() -> None:
    simulation, rate = _calculate_moving_pay()

    assert rate == 0.2
    # Every name stays in its place, and the moved input comes last.
    assert simulation.input_variables == ["age", "pay", "pay_before_change"]


def test_marginal_rate_on_a_chart_counts_pay_that_the_model_moved() -> None:
    axis = {"name": "pay", "period": "2026", "min": 0, "max": 30_000, "count": 3}

    simulation, rates = _calculate_moving_pay(pay=None, axes=[[axis]])

    assert rates == [0.0, 0.2, 0.2]
    assert simulation.input_variables == ["age", "pay", "pay_before_change"]


def test_marginal_rate_under_a_reform_counts_pay_that_the_model_moved() -> None:
    simulation, rate = _calculate_moving_pay(
        policy={"rate": {"2026-01-01.2100-12-31": 0.4}}
    )

    assert rate == 0.4
    assert copy(simulation).input_variables == ["age", "pay", "pay_before_change"]
    # A branch made before the move shares the old list, which stays as it was.
    assert simulation.early_branch.input_variables == ["age", "pay"]


def test_a_complete_input_list_is_left_alone() -> None:
    listed = ["pay", "age"]
    simulation = SimpleNamespace(
        input_variables=listed,
        get_input_variables=lambda *, include_computed_variables: ["age", "pay"],
    )

    list_moved_inputs(simulation)  # pyright: ignore[reportArgumentType]

    assert simulation.input_variables is listed
    assert listed == ["pay", "age"]


class SimulationWithReformedCredit:
    """Calculates a credit that is an input until a reform gives it a formula."""

    tax_benefit_system = SimpleNamespace(
        variables={
            name: SimpleNamespace(
                value_type=float,
                definition_period="year",
                is_input_variable=lambda is_input=is_input: is_input,
            )
            for name, is_input in (
                ("age", True),
                ("savings", True),
                ("state_credit", False),
            )
        },
        entities=[SimpleNamespace(key="person", plural="people")],
    )
    tax_benefit_system.get_variable = tax_benefit_system.variables.get

    def __init__(self, *, situation: dict) -> None:
        self.input_variables = list(situation["people"]["you"])

    def get_input_variables(self, *, include_computed_variables: bool) -> list[str]:
        assert not include_computed_variables
        return self.input_variables

    def get_population(self, _plural: str) -> SimpleNamespace:
        return SimpleNamespace(get_index=lambda _entity_id: 0, count=1)

    def calculate(
        self, name: str, _period: object, *, decode_enums: bool
    ) -> np.ndarray:
        assert name == "state_credit"
        return np.array([1_328.1])


def test_an_input_that_a_reform_gives_a_formula_shows_its_calculated_value() -> None:
    person = _calculate_with_stand_in(
        SimulationWithReformedCredit,
        {"people": {"you": {"age": {"2026": 40}}}},
        add_missing_variables=True,
    )

    assert person == {
        "age": {"2026": 40},
        "savings": {"2026": 0},
        "state_credit": {"2026": 1_328.1},
    }
