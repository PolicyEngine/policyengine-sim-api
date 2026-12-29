"""Tests for the tax-benefit system the household functions read their model from.

``load_country_household_model`` reads the variable, entity and parameter
lists and each reform parameter's value type from the system the country
package built when it was imported (``<package>.system.system``), and builds
no second system. The stand-in package tests import no country model; the
others use the installed US and UK models, and the US model takes about a
minute to load once.
"""

from __future__ import annotations

import importlib
import re
import sys
from types import ModuleType, SimpleNamespace
from uuid import UUID

import pytest
from policyengine_core.parameters import get_parameter
from policyengine_simulation_contract.household_execution import (
    HouseholdExecutionRequest,
    HouseholdExecutionResult,
    HouseholdWorkerIdentity,
)
from policyengine_simulation_executor import household_calculation
from policyengine_simulation_executor.household_calculation import (
    HouseholdCalculationDependencies,
    calculate_household,
    installed_household_bundle,
    load_country_household_model,
)
from policyengine_simulation_executor.household_inputs import HouseholdModelMetadata

STAND_IN_PACKAGE_NAME = "stand_in_country_package"
SYSTEM_MODULE_CONTENTS = (
    "the import-time system",
    "nothing",
    "an object of another type",
    "no system module",
)


class StandInPackage:
    """A stand-in country package: its system type and the system built at import.

    Its ``CountryTaxBenefitSystem`` has no variables, entities or parameters
    and counts how many times it is built after the package's import.
    """

    def __init__(self) -> None:
        stand_in = self

        class CountryTaxBenefitSystem:
            def __init__(self) -> None:
                stand_in.builds_after_import += 1
                self.entities: list[object] = []
                self.variables: dict[str, object] = {}
                self.parameters = None

        self.builds_after_import = 0
        self.import_time_system = CountryTaxBenefitSystem()
        self.builds_after_import = 0
        self.package = ModuleType(STAND_IN_PACKAGE_NAME)
        self.package.CountryTaxBenefitSystem = CountryTaxBenefitSystem  # pyright: ignore[reportAttributeAccessIssue]
        self.package.Simulation = object  # pyright: ignore[reportAttributeAccessIssue]


def _install_stand_in_package(
    monkeypatch: pytest.MonkeyPatch, country: str, *, system_module_contents: str
) -> StandInPackage:
    """Install a stand-in package, and the bundle naming it for ``country``.

    ``system_module_contents`` says what the package's ``system`` module holds
    as ``system``: "the import-time system", "nothing" or "an object of
    another type"; with "no system module", the package has no such module.
    """
    if system_module_contents not in SYSTEM_MODULE_CONTENTS:
        msg = f"unknown system module contents: {system_module_contents!r}"
        raise ValueError(msg)
    stand_in = StandInPackage()
    monkeypatch.setitem(sys.modules, STAND_IN_PACKAGE_NAME, stand_in.package)
    if system_module_contents != "no system module":
        system_module = ModuleType(f"{STAND_IN_PACKAGE_NAME}.system")
        if system_module_contents == "the import-time system":
            system_module.system = stand_in.import_time_system  # pyright: ignore[reportAttributeAccessIssue]
        elif system_module_contents == "an object of another type":
            system_module.system = object()  # pyright: ignore[reportAttributeAccessIssue]
        monkeypatch.setitem(sys.modules, system_module.__name__, system_module)
    bundle = SimpleNamespace(
        countries=[
            SimpleNamespace(
                country=country,
                country_package_name=STAND_IN_PACKAGE_NAME.replace("_", "-"),
            )
        ]
    )
    monkeypatch.setattr(
        household_calculation,
        "load_installed_bundle",
        lambda: SimpleNamespace(bundle=bundle),
    )
    return stand_in


# Each stand-in test uses its own country code: the loader keeps the models of
# up to four countries for the life of the process (``lru_cache``), so a model
# kept for one test's stand-in would answer for the next.


def test_the_model_is_the_system_the_package_built_at_import(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stand_in = _install_stand_in_package(
        monkeypatch,
        "stand_in_import_time_system",
        system_module_contents="the import-time system",
    )

    model = load_country_household_model("stand_in_import_time_system")

    assert model.tax_benefit_system is stand_in.import_time_system
    assert stand_in.builds_after_import == 0
    assert model.metadata == HouseholdModelMetadata.from_tax_benefit_system(
        stand_in.import_time_system  # pyright: ignore[reportArgumentType]
    )


@pytest.mark.parametrize(
    ("country", "system_module_contents"),
    [
        ("stand_in_without_system_module", "no system module"),
        ("stand_in_without_system_attribute", "nothing"),
        ("stand_in_with_system_of_another_type", "an object of another type"),
    ],
)
def test_a_package_without_its_import_time_system_is_refused(
    monkeypatch: pytest.MonkeyPatch, country: str, system_module_contents: str
) -> None:
    stand_in = _install_stand_in_package(
        monkeypatch, country, system_module_contents=system_module_contents
    )

    with pytest.raises(
        LookupError, match=re.escape(f"{STAND_IN_PACKAGE_NAME}.system.system")
    ):
        load_country_household_model(country)

    assert stand_in.builds_after_import == 0


def test_a_missing_dependency_of_the_system_module_is_raised_unchanged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stand_in = _install_stand_in_package(
        monkeypatch,
        "stand_in_with_missing_dependency",
        system_module_contents="no system module",
    )
    import_module = importlib.import_module

    def import_module_missing_a_dependency(name: str, package: str | None = None):
        if name == f"{STAND_IN_PACKAGE_NAME}.system":
            msg = "No module named 'missing_dependency'"
            raise ModuleNotFoundError(msg, name="missing_dependency")
        return import_module(name, package)

    monkeypatch.setattr(importlib, "import_module", import_module_missing_a_dependency)

    with pytest.raises(ModuleNotFoundError) as raised:
        load_country_household_model("stand_in_with_missing_dependency")

    assert raised.value.name == "missing_dependency"
    assert stand_in.builds_after_import == 0


COUNTRY_PACKAGE_NAMES = {"us": "policyengine_us", "uk": "policyengine_uk"}


@pytest.mark.parametrize("country", ["us", "uk"])
def test_the_installed_models_read_their_packages_import_time_systems(
    country: str,
) -> None:
    package_name = COUNTRY_PACKAGE_NAMES[country]
    import_time_system = importlib.import_module(f"{package_name}.system").system

    model = load_country_household_model(country)

    assert model.tax_benefit_system is import_time_system


# A household and a reform for each country, for checking that calculating
# households leaves the shared system as the package built it.

US_FAMILY = {
    "people": {
        "you": {"age": {"2026": 35}, "employment_income": {"2026": 30_000}},
        "your first dependent": {"age": {"2026": 5}},
    },
    "tax_units": {
        "your tax unit": {
            "members": ["you", "your first dependent"],
            "ctc": {"2026": None},
        }
    },
    "spm_units": {"your spm unit": {"members": ["you", "your first dependent"]}},
    "families": {"your family": {"members": ["you", "your first dependent"]}},
    "marital_units": {
        "your marital unit": {"members": ["you"]},
        "your first dependent's marital unit": {"members": ["your first dependent"]},
    },
    "households": {
        "your household": {
            "members": ["you", "your first dependent"],
            "state_name": {"2026": "TX"},
            "county_fips": {"2026": "48201"},
            "household_net_income": {"2026": None},
        }
    },
}
UK_SINGLE = {
    "people": {"you": {"age": {"2026": 40}, "employment_income": {"2026": 30_000}}},
    "benunits": {"your benefit unit": {"members": ["you"]}},
    "households": {
        "your household": {"members": ["you"], "household_net_income": {"2026": None}}
    },
}
HOUSEHOLDS_AND_REFORMED_PARAMETERS = {
    "us": (US_FAMILY, "gov.irs.credits.ctc.amount.base[0].amount", 5_000),
    "uk": (UK_SINGLE, "gov.hmrc.income_tax.rates.uk[0].rate", 0.3),
}


def _calculated_situation(
    country: str, household: dict, parameters: dict[str, dict[str, object]]
) -> dict:
    """Calculate ``household`` under ``parameters`` and return it."""
    request = HouseholdExecutionRequest.model_validate(
        {
            "calculation_id": UUID("00000000-0000-4000-8000-0000000000d7"),
            "country": country,
            "year": "2026",
            "household": household,
            "policy": {"parameters": parameters},
            "bundle": installed_household_bundle(country).model_dump(mode="json"),
        }
    )
    outcome = calculate_household(
        request,
        worker=HouseholdWorkerIdentity(
            application_name="policyengine-simulation-v2-d2-7",
            function_name=f"calculate_household_{country}",
        ),
        dependencies=HouseholdCalculationDependencies(),
    )
    assert isinstance(outcome, HouseholdExecutionResult), outcome
    return outcome.output.household.to_situation()


def _household_net_income(
    country: str, household: dict, parameters: dict[str, dict[str, object]]
) -> float:
    """Calculate ``household`` under ``parameters`` and return its net income."""
    situation = _calculated_situation(country, household, parameters)
    net_income = situation["households"]["your household"]["household_net_income"]
    assert isinstance(net_income["2026"], float)
    return net_income["2026"]


def _parameter_value_types(system) -> dict[str, type]:
    """Return each parameter's current value type, as reform values are converted.

    policyengine-uk keeps each removed parameter's path in the tree, and
    reading its values raises a ValueError naming its replacement; a reform
    can't set one, so those are left out.
    """
    value_types: dict[str, type] = {}
    for parameter in system.parameters.get_descendants():
        try:
            values = getattr(parameter, "values_list", None)
        except ValueError:
            continue
        if values:
            value_types[parameter.name] = type(values[-1].value)
    return value_types


def _parameter_values(system, parameter_name: str) -> list[tuple[str, object]]:
    """Return every dated value of one parameter."""
    parameter = get_parameter(system.parameters, parameter_name)
    return [(value.instant_str, value.value) for value in parameter.values_list]


@pytest.mark.parametrize("country", ["us", "uk"])
def test_calculations_leave_the_shared_system_as_a_fresh_build(country: str) -> None:
    household, reformed_parameter, reformed_value = HOUSEHOLDS_AND_REFORMED_PARAMETERS[
        country
    ]
    model = load_country_household_model(country)

    current_law_income = _household_net_income(country, household, {})
    reform_income = _household_net_income(
        country,
        household,
        {reformed_parameter: {"2026-01-01.2100-12-31": reformed_value}},
    )

    # The reform changed the result, so it was applied; the checks below show
    # that the shared system still holds current law.
    assert reform_income != current_law_income
    package = importlib.import_module(COUNTRY_PACKAGE_NAMES[country])
    fresh_system = package.CountryTaxBenefitSystem()
    fresh_metadata = HouseholdModelMetadata.from_tax_benefit_system(fresh_system)
    assert model.metadata == fresh_metadata
    assert (
        HouseholdModelMetadata.from_tax_benefit_system(model.tax_benefit_system)
        == fresh_metadata
    )
    assert _parameter_value_types(model.tax_benefit_system) == _parameter_value_types(
        fresh_system
    )
    assert _parameter_values(
        model.tax_benefit_system, reformed_parameter
    ) == _parameter_values(fresh_system, reformed_parameter)


def test_an_iowa_parents_marginal_tax_rate_counts_the_pay_the_model_moved() -> None:
    """The model works out this rate from a copy of the home's listed inputs."""
    you = {**US_FAMILY["people"]["you"], "marginal_tax_rate": {"2026": None}}
    home = {
        "members": ["you", "your first dependent"],
        "state_name": {"2026": "IA"},
    }
    household = {
        **US_FAMILY,
        "people": {**US_FAMILY["people"], "you": you},
        "households": {"your household": home},
    }

    situation = _calculated_situation("us", household, {})

    rate = situation["people"]["you"]["marginal_tax_rate"]["2026"]
    assert 0 < rate < 1
