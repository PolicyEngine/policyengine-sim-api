"""Models of API v1's two tables of a household simulation run's variables.

``household_run_variables`` records the variables a household report's run
calculates, and ``household_run_calculations`` a household run's extra
calculations, each of other variables or axes. API v1's v2 migration chain
creates both (D2 · 3a); these classes describe them, as ``tables`` describes
the others, and live apart from it only for its length. Each row names its
run together with the run's simulation, and that simulation together with
its type, which must be ``household``; deleting the run or the simulation
deletes the row.
"""

from __future__ import annotations

from datetime import datetime  # noqa: TC003  # SQLAlchemy reads Mapped annotations
from typing import TYPE_CHECKING, Any, ClassVar, Final
from uuid import UUID  # noqa: TC003  # SQLAlchemy reads Mapped annotations at run time

from sqlalchemy import (
    JSON,
    CheckConstraint,
    ForeignKeyConstraint,
    Index,
    Integer,
    PrimaryKeyConstraint,
    String,
    Uuid,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from policyengine_simulation_persistence.orm_base import (
    TABLE_SCHEMA,
    ServiceBase,
    enum_type,
    identifier_column,
    optional_timestamp_column,
    server_timestamp_column,
)
from policyengine_simulation_persistence.tables import (
    DEFINITION_KEY_LENGTH,
    MODAL_CALL_ID_LENGTH,
    SimulationStatus,
    SimulationType,
)

if TYPE_CHECKING:
    from sqlalchemy.orm import MappedColumn

# The extra calculations a request may join: a failed one never counts.
UNFAILED_HOUSEHOLD_CALCULATIONS: Final = "status <> 'failed'"


def _household_only_keys(
    table_name: str,
) -> tuple[ForeignKeyConstraint | CheckConstraint, ...]:
    """Return the keys and check that hold a row to a household simulation's run."""
    return (
        ForeignKeyConstraint(
            ["simulation_run_id", "simulation_id"],
            [
                f"{TABLE_SCHEMA}.simulation_runs.id",
                f"{TABLE_SCHEMA}.simulation_runs.simulation_id",
            ],
            name=f"fk_{table_name}_run",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["simulation_id", "simulation_type"],
            [
                f"{TABLE_SCHEMA}.simulations.id",
                f"{TABLE_SCHEMA}.simulations.simulation_type",
            ],
            name=f"fk_{table_name}_simulation",
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "simulation_type = 'household'", name=f"ck_{table_name}_household"
        ),
    )


def _variable_list_check(table_name: str) -> CheckConstraint:
    """Require ``variables`` to be a JSON array of at least one name.

    API v1 creates the check on PostgreSQL alone, whose functions it uses.
    """
    return CheckConstraint(
        "CASE WHEN json_typeof(variables) = 'array' "
        "THEN json_array_length(variables) > 0 ELSE false END",
        name=f"ck_{table_name}_variables",
    ).ddl_if(dialect="postgresql")


def _simulation_type_column() -> MappedColumn[SimulationType]:
    """Return the row's simulation type, which its check holds to ``household``."""
    return mapped_column(enum_type(SimulationType, "v2_simulation_type"))


class HouseholdRunVariables(ServiceBase):
    """The variables a household simulation run calculates, one row per run.

    The service records the names a household report's create or re-run
    lists, sorted and each once, with each run it inserts. A household run
    with no row calculates every variable.
    """

    __tablename__ = "household_run_variables"
    __table_args__: ClassVar = (
        PrimaryKeyConstraint("simulation_run_id", name="pk_household_run_variables"),
        *_household_only_keys("household_run_variables"),
        _variable_list_check("household_run_variables"),
    )

    simulation_run_id: Mapped[UUID] = mapped_column(Uuid)
    simulation_id: Mapped[UUID] = mapped_column(Uuid)
    simulation_type: Mapped[SimulationType] = _simulation_type_column()
    variables: Mapped[list[str]] = mapped_column(JSON)
    created_at: Mapped[datetime] = server_timestamp_column()


class HouseholdRunCalculation(ServiceBase):
    """One extra calculation of a household simulation run, and its result.

    ``variables`` are the sorted names to calculate, and ``axes`` the
    variation, or SQL NULL for the household as stored; ``calculation_key``
    is the SHA-256 of the two, in the format ``key_version`` names. The
    household, policy, dynamic, year and versions are the run's. As for a
    cliff calculation, the service inserts it pending and records the Modal
    call it starts, or fails it when Modal refuses the call; the household
    function claims it under its call and records the calculated household
    (``result``) or the failure. A run has at most one calculation of each
    request that hasn't failed, so identical requests join it.
    """

    __tablename__ = "household_run_calculations"
    __table_args__: ClassVar = (
        PrimaryKeyConstraint("id", name="pk_household_run_calculations"),
        *_household_only_keys("household_run_calculations"),
        _variable_list_check("household_run_calculations"),
        CheckConstraint(
            "axes IS NULL OR json_typeof(axes) = 'array'",
            name="ck_household_run_calculations_axes",
        ).ddl_if(dialect="postgresql"),
        CheckConstraint(
            "key_version > 0", name="ck_household_run_calculations_key_version"
        ),
        CheckConstraint(
            "length(calculation_key) = 64 "
            "AND ltrim(calculation_key, '0123456789abcdef') = ''",
            name="ck_household_run_calculations_calculation_key",
        ),
        CheckConstraint(
            "status NOT IN ('succeeded', 'failed') OR completed_at IS NOT NULL",
            name="ck_household_run_calculations_finished_completion",
        ),
        CheckConstraint(
            "(status = 'succeeded') = (result IS NOT NULL)",
            name="ck_household_run_calculations_result_when_succeeded",
        ),
        Index("ix_household_run_calculations_simulation_run_id", "simulation_run_id"),
        # For the stuck-run sweep, which judges a calculation by its age.
        Index(
            "ix_household_run_calculations_status_started_at", "status", "started_at"
        ),
        # One calculation of each request per run that hasn't failed:
        # find-or-create's conflict target, so identical requests join one.
        Index(
            "uq_household_run_calculations_unfailed",
            "simulation_run_id",
            "key_version",
            "calculation_key",
            unique=True,
            postgresql_where=text(UNFAILED_HOUSEHOLD_CALCULATIONS),
        ),
    )

    id: Mapped[UUID] = identifier_column()
    created_at: Mapped[datetime] = server_timestamp_column()
    updated_at: Mapped[datetime] = server_timestamp_column()
    simulation_run_id: Mapped[UUID] = mapped_column(Uuid)
    simulation_id: Mapped[UUID] = mapped_column(Uuid)
    simulation_type: Mapped[SimulationType] = _simulation_type_column()
    variables: Mapped[list[str]] = mapped_column(JSON)
    # None is written as SQL NULL, here and in ``result``.
    axes: Mapped[list[Any] | None] = mapped_column(JSON(none_as_null=True))
    key_version: Mapped[int] = mapped_column(Integer)
    calculation_key: Mapped[str] = mapped_column(String(DEFINITION_KEY_LENGTH))
    status: Mapped[SimulationStatus] = mapped_column(
        enum_type(SimulationStatus, "v2_simulation_status")
    )
    modal_call_id: Mapped[str | None] = mapped_column(String(MODAL_CALL_ID_LENGTH))
    error_message: Mapped[str | None] = mapped_column(String)
    result: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True))
    started_at: Mapped[datetime | None] = optional_timestamp_column()
    completed_at: Mapped[datetime | None] = optional_timestamp_column()
