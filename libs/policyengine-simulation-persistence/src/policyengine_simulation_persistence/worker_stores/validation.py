"""Live, DML-only qualification of the API-owned API v2 schema."""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import TYPE_CHECKING
from uuid import uuid4

from sqlalchemy import (
    JSON,
    DateTime,
    Index,
    Integer,
    String,
    UniqueConstraint,
    delete,
    func,
    inspect,
    select,
    update,
)
from sqlalchemy.dialects.postgresql import ENUM, UUID, insert
from sqlalchemy.exc import DBAPIError, OperationalError, SQLAlchemyError

from policyengine_simulation_persistence.worker_stores.engine import (
    WITHOUT_OBJECT_SYNC,
    inspect_live_schema,
)
from policyengine_simulation_persistence.worker_stores.tables import (
    REPORT_CHECK_CONSTRAINTS,
    REPORT_IDENTITY_CONSTRAINT,
    REPORT_TABLE_NAME,
    SIMULATION_CHECK_CONSTRAINTS,
    SIMULATION_IDENTITY_CONSTRAINT,
    SIMULATION_TABLE_NAME,
    ComparisonReport,
    ComparisonSimulation,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from sqlalchemy.engine.reflection import Inspector
    from sqlalchemy.orm import Session, sessionmaker

REQUIRED_TABLE_PRIVILEGES = ("SELECT", "INSERT", "UPDATE", "DELETE")
FORBIDDEN_TABLE_PRIVILEGES = ("TRUNCATE", "REFERENCES", "TRIGGER")
# The check connects through a session pooler that refuses clients while it is
# full, and may lose a connection, so each step gets several attempts.
STEP_ATTEMPTS = 5
FIRST_RETRY_DELAY_SECONDS = 1.0


class Stage12RuntimeAccessError(RuntimeError):
    """The deployed schema or shared runtime credential is not usable safely."""


def _require_column_type(expected: object, actual: object, *, column: str) -> None:
    if isinstance(expected, ENUM):
        _require_enum_type(expected, actual, column=column)
        return
    if not _column_type_matches(expected, actual):
        msg = f"{column} has an unexpected type"
        raise Stage12RuntimeAccessError(msg)


def _require_enum_type(expected: ENUM, actual: object, *, column: str) -> None:
    """Require a live enum with the declared name and values in order."""
    if not isinstance(actual, ENUM):
        msg = f"{column} has an unexpected type"
        raise Stage12RuntimeAccessError(msg)
    if expected.name != actual.name or tuple(expected.enums) != tuple(actual.enums):
        msg = f"{column} has an unexpected enum"
        raise Stage12RuntimeAccessError(msg)


def _column_type_matches(expected: object, actual: object) -> bool:
    """Return whether a live non-enum column type satisfies the declared one.

    Declared types this module does not check always match.
    """
    if isinstance(expected, UUID):
        return isinstance(actual, UUID)
    if isinstance(expected, JSON):
        return isinstance(actual, JSON)
    if isinstance(expected, DateTime):
        return isinstance(actual, DateTime) and bool(actual.timezone)
    if isinstance(expected, String):
        return isinstance(actual, String) and expected.length == actual.length
    if isinstance(expected, Integer):
        return isinstance(actual, Integer)
    return True


def _validate_table_schema(
    live_schema: Inspector,
    *,
    model: type[ComparisonReport | ComparisonSimulation],
    table_name: str,
    identity_constraint: str,
    check_constraints: frozenset[str],
) -> None:
    mapper = inspect(model)
    live_columns = {
        item["name"]: item
        for item in live_schema.get_columns(table_name, schema="public")
    }
    declared_columns = list(mapper.columns)
    if set(live_columns) != {item.name for item in declared_columns}:
        msg = f"{table_name} columns do not match the synchronized mapping"
        raise Stage12RuntimeAccessError(msg)
    for declared in declared_columns:
        live = live_columns[declared.name]
        if declared.nullable != live["nullable"]:
            msg = f"{table_name}.{declared.name} has unexpected nullability"
            raise Stage12RuntimeAccessError(msg)
        _require_column_type(
            declared.type,
            live["type"],
            column=f"{table_name}.{declared.name}",
        )

    primary_key = live_schema.get_pk_constraint(table_name, schema="public")
    declared_primary_key = [column.name for column in mapper.primary_key]
    if primary_key.get("constrained_columns") != declared_primary_key:
        msg = f"{table_name} has an unexpected primary key"
        raise Stage12RuntimeAccessError(msg)

    unique_constraints = {
        item.get("name"): tuple(item.get("column_names") or ())
        for item in live_schema.get_unique_constraints(table_name, schema="public")
    }
    declared_unique = next(
        constraint
        for constraint in model.__table_args__
        if isinstance(constraint, UniqueConstraint)
        and constraint.name == identity_constraint
    )
    if unique_constraints.get(identity_constraint) != tuple(
        column.name for column in declared_unique.columns
    ):
        msg = f"{table_name} has an unexpected identity constraint"
        raise Stage12RuntimeAccessError(msg)

    live_checks = {
        item.get("name")
        for item in live_schema.get_check_constraints(table_name, schema="public")
    }
    if not check_constraints.issubset(live_checks):
        msg = f"{table_name} is missing required check constraints"
        raise Stage12RuntimeAccessError(msg)

    live_indexes = {
        item.get("name"): tuple(item.get("column_names") or ())
        for item in live_schema.get_indexes(table_name, schema="public")
    }
    declared_indexes = {
        index.name: tuple(column.name for column in index.columns)
        for index in model.__table_args__
        if isinstance(index, Index)
    }
    for name, columns in declared_indexes.items():
        if live_indexes.get(name) != columns:
            msg = f"{table_name} is missing the expected {name} index"
            raise Stage12RuntimeAccessError(msg)


def _validate_foreign_key(live_schema: Inspector) -> None:
    foreign_keys = live_schema.get_foreign_keys(
        SIMULATION_TABLE_NAME,
        schema="public",
    )
    expected = next(
        (
            item
            for item in foreign_keys
            if item.get("constrained_columns") == ["evaluation_id"]
        ),
        None,
    )
    if expected is None:
        msg = "simulation parent foreign key is missing"
        raise Stage12RuntimeAccessError(msg)
    if (
        expected.get("referred_schema") not in {None, "public"}
        or expected.get("referred_table") != REPORT_TABLE_NAME
        or expected.get("referred_columns") != ["evaluation_id"]
        or (expected.get("options") or {}).get("ondelete") != "CASCADE"
    ):
        msg = "simulation parent foreign key has an unexpected definition"
        raise Stage12RuntimeAccessError(msg)


def _has_schema_privilege(session: Session, privilege: str) -> bool:
    return bool(
        session.execute(
            select(func.has_schema_privilege("public", privilege))
        ).scalar_one()
    )


def _has_table_privilege(
    session: Session,
    table_name: str,
    privilege: str,
) -> bool:
    return bool(
        session.execute(
            select(
                func.has_table_privilege(
                    f"public.{table_name}",
                    privilege,
                )
            )
        ).scalar_one()
    )


def _validate_permissions(session: Session, *, expected_role: str) -> None:
    current_role = session.execute(select(func.current_user())).scalar_one()
    if current_role != expected_role:
        msg = "API v2 credential authenticated as an unexpected role"
        raise Stage12RuntimeAccessError(msg)
    if not _has_schema_privilege(session, "USAGE"):
        msg = "runtime role lacks public-schema USAGE"
        raise Stage12RuntimeAccessError(msg)
    if _has_schema_privilege(session, "CREATE"):
        msg = "runtime role has public-schema CREATE"
        raise Stage12RuntimeAccessError(msg)
    for table_name in (REPORT_TABLE_NAME, SIMULATION_TABLE_NAME):
        for privilege in REQUIRED_TABLE_PRIVILEGES:
            if not _has_table_privilege(session, table_name, privilege):
                msg = f"runtime role lacks {privilege} on {table_name}"
                raise Stage12RuntimeAccessError(msg)
        for privilege in FORBIDDEN_TABLE_PRIVILEGES:
            if _has_table_privilege(session, table_name, privilege):
                msg = f"runtime role unexpectedly has {privilege} on {table_name}"
                raise Stage12RuntimeAccessError(msg)


def _exercise_runtime_dml(session: Session, *, environment: str) -> None:
    evaluation_id = uuid4()
    simulation_execution_id = uuid4()
    now = datetime.now(UTC)
    retention_expires_at = now + timedelta(days=1)
    digest = "0" * 64
    report_values = {
        "evaluation_id": evaluation_id,
        "contract_version": 1,
        "status": "pending",
        "aggregation_status": "not_started",
        "environment": environment,
        "calculation_flow": "infrastructure_validation",
        "originating_request_id": f"validation-{evaluation_id}",
        "observability_id": None,
        "production_identity": f"validation-{evaluation_id}",
        "incumbent_execution_id": None,
        "worker_version": "validation",
        "modal_application": "stage12-infrastructure-validation",
        "report_coordinator_callable": "coordinate_report",
        "version_manifest_sha256": digest,
        "policyengine_version": "validation",
        "country_package_name": "policyengine-validation",
        "country_package_version": "validation",
        "country": "us",
        "dataset_identity": "validation",
        "dataset_uri": "hf://validation/dataset@revision",
        "data_package_name": "validation-data",
        "data_package_version": "validation",
        "data_artifact_revision": "revision",
        "coordinator_invocation_id": None,
        "error_code": None,
        "error_summary": None,
        "aggregate_output_uri": None,
        "aggregate_output_sha256": None,
        "aggregate_schema_version": None,
        "comparison_status": "pending",
        "comparison_output_uri": None,
        "comparison_output_sha256": None,
        "comparison_schema_version": None,
        "comparison_completed_at": None,
        "comparison_error_code": None,
        "comparison_error_summary": None,
        "created_at": now,
        "updated_at": now,
        "started_at": None,
        "completed_at": None,
        "retention_expires_at": retention_expires_at,
    }
    inserted_report = session.execute(
        insert(ComparisonReport)
        .values(**report_values)
        .returning(ComparisonReport.evaluation_id)
    ).scalar_one()
    if inserted_report != evaluation_id:
        msg = "report DML canary insert failed"
        raise Stage12RuntimeAccessError(msg)
    selected_report = session.execute(
        select(ComparisonReport.evaluation_id).where(
            ComparisonReport.evaluation_id == evaluation_id
        )
    ).scalar_one()
    if selected_report != evaluation_id:
        msg = "report DML canary select failed"
        raise Stage12RuntimeAccessError(msg)
    updated_report = session.execute(
        update(ComparisonReport)
        .where(ComparisonReport.evaluation_id == evaluation_id)
        .values(updated_at=datetime.now(UTC))
        .returning(ComparisonReport.evaluation_id),
        execution_options=WITHOUT_OBJECT_SYNC,
    ).scalar_one()
    if updated_report != evaluation_id:
        msg = "report DML canary update failed"
        raise Stage12RuntimeAccessError(msg)

    simulation_values = {
        "simulation_execution_id": simulation_execution_id,
        "evaluation_id": evaluation_id,
        "contract_version": 1,
        "role": "baseline",
        "input_sha256": digest,
        "worker_version": "validation",
        "modal_application": "stage12-infrastructure-validation",
        "simulation_callable": "run_single_simulation_us",
        "version_manifest_sha256": digest,
        "modal_invocation_id": None,
        "status": "pending",
        "error_code": None,
        "error_summary": None,
        "output_uri": None,
        "output_sha256": None,
        "output_schema_version": None,
        "row_identity_columns": None,
        "row_count": None,
        "row_identity_sha256": None,
        "created_at": now,
        "updated_at": now,
        "started_at": None,
        "completed_at": None,
        "retention_expires_at": retention_expires_at,
    }
    inserted_simulation = session.execute(
        insert(ComparisonSimulation)
        .values(**simulation_values)
        .returning(ComparisonSimulation.simulation_execution_id)
    ).scalar_one()
    if inserted_simulation != simulation_execution_id:
        msg = "simulation DML canary insert failed"
        raise Stage12RuntimeAccessError(msg)
    selected_simulation = session.execute(
        select(ComparisonSimulation.simulation_execution_id).where(
            ComparisonSimulation.simulation_execution_id == simulation_execution_id
        )
    ).scalar_one()
    if selected_simulation != simulation_execution_id:
        msg = "simulation DML canary select failed"
        raise Stage12RuntimeAccessError(msg)
    updated_simulation = session.execute(
        update(ComparisonSimulation)
        .where(ComparisonSimulation.simulation_execution_id == simulation_execution_id)
        .values(updated_at=datetime.now(UTC))
        .returning(ComparisonSimulation.simulation_execution_id),
        execution_options=WITHOUT_OBJECT_SYNC,
    ).scalar_one()
    if updated_simulation != simulation_execution_id:
        msg = "simulation DML canary update failed"
        raise Stage12RuntimeAccessError(msg)
    deleted_simulation = session.execute(
        delete(ComparisonSimulation)
        .where(ComparisonSimulation.simulation_execution_id == simulation_execution_id)
        .returning(ComparisonSimulation.simulation_execution_id),
        execution_options=WITHOUT_OBJECT_SYNC,
    ).scalar_one()
    if deleted_simulation != simulation_execution_id:
        msg = "simulation DML canary delete failed"
        raise Stage12RuntimeAccessError(msg)
    deleted_report = session.execute(
        delete(ComparisonReport)
        .where(ComparisonReport.evaluation_id == evaluation_id)
        .returning(ComparisonReport.evaluation_id),
        execution_options=WITHOUT_OBJECT_SYNC,
    ).scalar_one()
    if deleted_report != evaluation_id:
        msg = "report DML canary delete failed"
        raise Stage12RuntimeAccessError(msg)


def _connection_failed(error: DBAPIError) -> bool:
    """Return whether ``error`` is about the connection rather than the check.

    A pooler ending a connection can report it with any error class, such as
    ``InternalError``, so SQLAlchemy's finding that the connection is gone counts
    as well as ``OperationalError``.
    """
    return isinstance(error, OperationalError) or error.connection_invalidated


def _retrying_connection_failures[StepResult](
    step: Callable[[], StepResult],
) -> StepResult:
    """Run a step of the check, again after each connection failure.

    Every step can be repeated: it only reads, or its writes are rolled back.
    The last attempt's error is raised.
    """
    delay = FIRST_RETRY_DELAY_SECONDS
    for _ in range(STEP_ATTEMPTS - 1):
        try:
            return step()
        except DBAPIError as error:
            if not _connection_failed(error):
                raise
        time.sleep(delay)
        delay *= 2
    return step()


def _check_role(session_factory: sessionmaker[Session], expected_role: str) -> None:
    with session_factory() as session:
        _validate_permissions(session, expected_role=expected_role)


def _check_schema(live_schema: Inspector) -> None:
    """Compare the live tables with the models."""
    _validate_table_schema(
        live_schema,
        model=ComparisonReport,
        table_name=REPORT_TABLE_NAME,
        identity_constraint=REPORT_IDENTITY_CONSTRAINT,
        check_constraints=REPORT_CHECK_CONSTRAINTS,
    )
    _validate_table_schema(
        live_schema,
        model=ComparisonSimulation,
        table_name=SIMULATION_TABLE_NAME,
        identity_constraint=SIMULATION_IDENTITY_CONSTRAINT,
        check_constraints=SIMULATION_CHECK_CONSTRAINTS,
    )
    _validate_foreign_key(live_schema)


def _check_writes(session_factory: sessionmaker[Session], environment: str) -> None:
    with session_factory() as session:
        try:
            _exercise_runtime_dml(session, environment=environment)
        finally:
            session.rollback()


def validate_runtime_database(
    session_factory: sessionmaker[Session],
    *,
    expected_role: str,
    environment: str,
) -> None:
    """Inspect the live schema and roll back a complete typed DML canary.

    It holds one connection at a time, since a session pooler may have one
    free, and retries each step a bounded number of times when the database
    refuses or loses a connection. With a factory from
    ``create_stage12_check_session_factory``, every step shares one connection.
    """
    if environment not in {"staging", "production"}:
        msg = "environment must be staging or production"
        raise Stage12RuntimeAccessError(msg)
    try:
        _retrying_connection_failures(
            partial(_check_role, session_factory, expected_role)
        )
        live_schema = _retrying_connection_failures(
            partial(inspect_live_schema, session_factory)
        )
        _retrying_connection_failures(partial(_check_schema, live_schema))
        _retrying_connection_failures(
            partial(_check_writes, session_factory, environment)
        )
    except Stage12RuntimeAccessError:
        raise
    except SQLAlchemyError as error:
        msg = f"API v2 runtime database verification failed ({type(error).__name__})"
        raise Stage12RuntimeAccessError(msg) from None
