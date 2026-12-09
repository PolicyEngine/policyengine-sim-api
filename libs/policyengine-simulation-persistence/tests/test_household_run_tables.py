"""Sim's models of API v1's two household run tables (D2 · 3a).

``household_run_variables`` records the variables a household simulation run
calculates, and ``household_run_calculations`` a household run's extra
calculations. The CI comparison checks the models against the tables API
v1's chain builds; these check what the service's writes rely on.
"""

from __future__ import annotations

from policyengine_simulation_persistence import (
    HouseholdRunCalculation,
    HouseholdRunVariables,
    Simulation,
    SimulationRun,
    SimulationStatus,
    SimulationType,
    service_metadata,
)
from sqlalchemy import JSON, ForeignKeyConstraint, Table, UniqueConstraint


def _foreign_keys(table: Table) -> dict[str, tuple[tuple[str, ...], str, str]]:
    """Return each key's columns, the columns it names, and its delete rule."""
    keys = {}
    for constraint in table.constraints:
        if not isinstance(constraint, ForeignKeyConstraint):
            continue
        named_columns = ", ".join(
            element.column.name for element in constraint.elements
        )
        keys[str(constraint.name)] = (
            tuple(constraint.column_keys),
            f"{constraint.referred_table.name}({named_columns})",
            str(constraint.ondelete),
        )
    return keys


def _unique_keys(table: Table) -> dict[str, tuple[str, ...]]:
    return {
        str(constraint.name): tuple(column.name for column in constraint.columns)
        for constraint in table.constraints
        if isinstance(constraint, UniqueConstraint)
    }


def test_both_tables_are_among_the_tables_the_service_creates_rows_in() -> None:
    assert {"household_run_variables", "household_run_calculations"} <= {
        table.name for table in service_metadata.tables.values()
    }


def test_each_row_names_a_household_run_and_goes_with_it() -> None:
    """Each table names its run with the run's simulation, and the simulation's type."""
    for model in (HouseholdRunVariables, HouseholdRunCalculation):
        table = model.__table__
        table_name = table.name

        assert _foreign_keys(table) == {
            f"fk_{table_name}_run": (
                ("simulation_run_id", "simulation_id"),
                "simulation_runs(id, simulation_id)",
                "CASCADE",
            ),
            f"fk_{table_name}_simulation": (
                ("simulation_id", "simulation_type"),
                "simulations(id, simulation_type)",
                "CASCADE",
            ),
        }, table_name
        assert table.c.simulation_type.type.enums == list(SimulationType)


def test_the_keys_name_unique_constraints_of_simulations_and_their_runs() -> None:
    assert _unique_keys(Simulation.__table__)["uq_simulations_id_type"] == (
        "id",
        "simulation_type",
    )
    assert _unique_keys(SimulationRun.__table__)[
        "uq_simulation_runs_id_simulation"
    ] == ("id", "simulation_id")


def test_a_run_records_one_variable_list() -> None:
    table = HouseholdRunVariables.__table__

    assert [column.name for column in table.primary_key.columns] == [
        "simulation_run_id"
    ]
    assert isinstance(table.c.variables.type, JSON)


def test_a_run_has_one_unfailed_extra_calculation_of_each_request() -> None:
    """A failed calculation stays recorded, and a later request starts another."""
    table = HouseholdRunCalculation.__table__
    (index,) = (
        index
        for index in table.indexes
        if index.name == "uq_household_run_calculations_unfailed"
    )

    assert index.unique is True
    assert tuple(column.name for column in index.columns) == (
        "simulation_run_id",
        "key_version",
        "calculation_key",
    )
    assert str(index.dialect_options["postgresql"]["where"]) == "status <> 'failed'"
    assert table.c.status.type.enums == list(SimulationStatus)


def test_absent_axes_and_results_are_stored_as_sql_null() -> None:
    columns = HouseholdRunCalculation.__table__.c

    assert columns.axes.type.none_as_null is True
    assert columns.result.type.none_as_null is True
    assert columns.axes.nullable is True
    assert columns.result.nullable is True
