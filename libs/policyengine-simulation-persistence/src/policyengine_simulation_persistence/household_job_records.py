"""The simulation service's reads and writes for a household calculation.

A household calculation is one ``household_jobs`` row, which the service
creates and a household function on Modal calculates. The service reads the
stored household and the catalog version from API v1's tables, or for a
household given in the request the catalog version alone, creates the job
``pending`` with no Modal call ID, naming the stored household, policy and
dynamic it applies (none for a household given in the request, whose
situation and parameter values the job keeps), starts the call, then
records the
call's ID, or fails the job at once when Modal refuses the call. Both updates
apply only while the job is still ``pending`` with no call ID: the household
function may already have claimed it, and the stuck-run sweep fails a pending
job no call was recorded for. The household function writes the rest:
``running``, then the result and ``succeeded`` or ``failed``.

Every function takes an ORM session, so the caller chooses the transactions.
Reads select the mapped classes' attributes, so they return what the database
holds now, whatever the session has loaded. Each update is one conditional
statement that leaves the session's objects alone, and sets only the columns
the service's role may update, with ``updated_at``, whose automatic update
API v1's models make on their own side only.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from sqlalchemy import ForeignKeyConstraint, func, select, update
from sqlalchemy.exc import IntegrityError

from policyengine_simulation_persistence.input_tables import (
    MODEL_NAME_PREFIX,
    Household,
    TaxBenefitModel,
    TaxBenefitModelVersion,
)
from policyengine_simulation_persistence.tables import (
    HouseholdJob,
    HouseholdJobStatus,
)

if TYPE_CHECKING:
    from datetime import datetime
    from uuid import UUID

    from sqlalchemy import ColumnElement
    from sqlalchemy.orm import Session

# PostgreSQL's SQLSTATE for a row naming one that does not exist.
FOREIGN_KEY_VIOLATION = "23503"
# Each of the job's foreign keys, by name, and the column it constrains.
_KEY_COLUMNS = {
    str(constraint.name): constraint.column_keys[0]
    for constraint in HouseholdJob.__table_args__
    if isinstance(constraint, ForeignKeyConstraint)
}


@dataclass(frozen=True)
class StoredHousehold:
    """A household as API v1 stores it.

    ``document`` lists the people and each group entity as records with an
    ``id`` and ``values``, each person naming its groups, and may hold a saved
    SPM selection (``spm``). ``default_year`` is the year it describes, or
    None for a household saved without one.
    """

    id: UUID
    country: str
    default_year: int | None
    document: dict[str, Any]


@dataclass(frozen=True)
class NewHouseholdJob:
    """A household job to create, ``pending`` and with no Modal call yet.

    ``household_id``, ``policy_id`` and ``dynamic_id`` name the stored
    household, policy and dynamic it applies, each None for none: a household
    given in the request names none of them, and its job keeps the situation
    in ``household_situation`` and any parameter values sent with it in
    ``policy_parameter_values`` instead. ``request_data`` holds the
    calculation's options as the service received them.
    """

    id: UUID
    country: str
    household_id: UUID | None
    policy_id: UUID | None
    dynamic_id: UUID | None
    year: int
    request_data: dict[str, Any]
    tax_benefit_model_version_id: UUID
    country_package_version: str
    policyengine_version: str
    household_situation: dict[str, Any] | None = None
    policy_parameter_values: dict[str, Any] | None = None


@dataclass(frozen=True)
class HouseholdJobRecord:
    """A household job as it stands.

    ``result`` is the household function's outcome document, set once it
    has finished: the calculated household, or the failure with its reason.
    ``error_message`` summarizes a failure in one line. ``household_id`` is
    None for a household given in the request.
    """

    id: UUID
    status: HouseholdJobStatus
    country: str
    household_id: UUID | None
    policy_id: UUID | None
    dynamic_id: UUID | None
    year: int
    request_data: dict[str, Any]
    tax_benefit_model_version_id: UUID
    country_package_version: str
    policyengine_version: str
    modal_call_id: str | None
    result: dict[str, Any] | None
    error_message: str | None
    created_at: datetime
    started_at: datetime | None
    completed_at: datetime | None


class HouseholdJobReferenceError(LookupError):
    """The database refused a job naming a row that does not exist.

    ``column_name`` is the job's column whose foreign key refused it, or None
    when the database named a key the job's table doesn't have.
    """

    def __init__(self, column_name: str | None) -> None:
        """Keep the column whose key refused the job."""
        self.column_name = column_name
        super().__init__(
            f"the household job's {column_name or 'reference'} names no row"
        )


def read_catalog_version_id(
    session: Session, *, country: str, policyengine_version: str
) -> UUID | None:
    """Return the id of the country's catalog version for a .py version, or None."""
    return session.execute(
        select(TaxBenefitModelVersion.id)
        .join(TaxBenefitModel, TaxBenefitModel.id == TaxBenefitModelVersion.model_id)
        .where(
            TaxBenefitModel.name == f"{MODEL_NAME_PREFIX}{country}",
            TaxBenefitModelVersion.version == policyengine_version,
        )
    ).scalar_one_or_none()


def read_stored_household(
    session: Session, *, country: str, household_id: UUID
) -> StoredHousehold | None:
    """Return the country's stored household, or None when it has no such one."""
    row = session.execute(
        select(Household.default_year, Household.household_data).where(
            Household.id == household_id, Household.country_id == country
        )
    ).one_or_none()
    if row is None:
        return None
    return StoredHousehold(
        id=household_id,
        country=country,
        default_year=row.default_year,
        document=row.household_data,
    )


def insert_household_job(session: Session, job: NewHouseholdJob) -> None:
    """Create the job ``pending``, with no Modal call ID.

    The row is flushed here, so a failure of its INSERT is raised here and
    never at the commit. Raise HouseholdJobReferenceError when the database
    refuses a row it names. The refusal ends the caller's transaction, or its
    savepoint.
    """
    session.add(
        HouseholdJob(
            id=job.id,
            country=job.country,
            household_id=job.household_id,
            household_situation=job.household_situation,
            policy_parameter_values=job.policy_parameter_values,
            policy_id=job.policy_id,
            dynamic_id=job.dynamic_id,
            year=job.year,
            request_data=job.request_data,
            tax_benefit_model_version_id=job.tax_benefit_model_version_id,
            country_package_version=job.country_package_version,
            policyengine_version=job.policyengine_version,
            status=HouseholdJobStatus.PENDING,
            modal_call_id=None,
        )
    )
    try:
        session.flush()
    except IntegrityError as error:
        driver_error = error.orig
        if getattr(driver_error, "sqlstate", None) != FOREIGN_KEY_VIOLATION:
            raise
        constraint_name = getattr(
            getattr(driver_error, "diag", None), "constraint_name", None
        )
        raise HouseholdJobReferenceError(
            _KEY_COLUMNS.get(str(constraint_name))
        ) from None


def _pending_without_call(job_id: UUID) -> tuple[ColumnElement[bool], ...]:
    return (
        HouseholdJob.id == job_id,
        HouseholdJob.status == HouseholdJobStatus.PENDING,
        HouseholdJob.modal_call_id.is_(None),
    )


def record_household_call(
    session: Session, *, job_id: UUID, modal_call_id: str
) -> HouseholdJobStatus | None:
    """Record the job's Modal call ID while it is pending with none.

    Return the job's status afterwards, or None when there is no such job. A
    job the household function has claimed already keeps its claim.
    """
    recorded = session.execute(
        update(HouseholdJob)
        .where(*_pending_without_call(job_id))
        .values(modal_call_id=modal_call_id, updated_at=func.now())
        .returning(HouseholdJob.status)
        .execution_options(synchronize_session=False)
    ).scalar_one_or_none()
    if recorded is not None:
        return HouseholdJobStatus(recorded)
    status = session.execute(
        select(HouseholdJob.status).where(HouseholdJob.id == job_id)
    ).scalar_one_or_none()
    return None if status is None else HouseholdJobStatus(status)


def fail_unstarted_household_job(
    session: Session, *, job_id: UUID, error_message: str
) -> bool:
    """Fail the job at once while it is pending with no Modal call ID.

    Return whether it was failed: a job a call has been recorded for, or one
    the household function has claimed, is left as it is.
    """
    failed = session.execute(
        update(HouseholdJob)
        .where(*_pending_without_call(job_id))
        .values(
            status=HouseholdJobStatus.FAILED,
            error_message=error_message,
            completed_at=func.now(),
            updated_at=func.now(),
        )
        .returning(HouseholdJob.id)
        .execution_options(synchronize_session=False)
    ).scalar_one_or_none()
    return failed is not None


def read_household_job(session: Session, job_id: UUID) -> HouseholdJobRecord | None:
    """Return the household job as it stands, or None when there is no such job."""
    row = session.execute(
        select(
            HouseholdJob.id,
            HouseholdJob.status,
            HouseholdJob.country,
            HouseholdJob.household_id,
            HouseholdJob.policy_id,
            HouseholdJob.dynamic_id,
            HouseholdJob.year,
            HouseholdJob.request_data,
            HouseholdJob.tax_benefit_model_version_id,
            HouseholdJob.country_package_version,
            HouseholdJob.policyengine_version,
            HouseholdJob.modal_call_id,
            HouseholdJob.result,
            HouseholdJob.error_message,
            HouseholdJob.created_at,
            HouseholdJob.started_at,
            HouseholdJob.completed_at,
        ).where(HouseholdJob.id == job_id)
    ).one_or_none()
    if row is None:
        return None
    return HouseholdJobRecord(
        id=row.id,
        status=HouseholdJobStatus(row.status),
        country=row.country,
        household_id=row.household_id,
        policy_id=row.policy_id,
        dynamic_id=row.dynamic_id,
        year=row.year,
        request_data=row.request_data,
        tax_benefit_model_version_id=row.tax_benefit_model_version_id,
        country_package_version=row.country_package_version,
        policyengine_version=row.policyengine_version,
        modal_call_id=row.modal_call_id,
        result=row.result,
        error_message=row.error_message,
        created_at=row.created_at,
        started_at=row.started_at,
        completed_at=row.completed_at,
    )
