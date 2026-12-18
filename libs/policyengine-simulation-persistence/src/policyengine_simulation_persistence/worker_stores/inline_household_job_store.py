"""Deleting finished inline household jobs of versions a deploy doesn't keep.

The store runs as the Modal worker role. A household calculation of a
household given in the request stores no household or policy: its
``household_jobs`` row, which names no household, keeps the situation, the
request's options and the result. Each deploy of the simulation service
deletes such a row once it has finished, succeeded or failed, on versions
other than those the deploy keeps for its country (the default's and the
version before it), so the situations callers send are kept only until the
versions that calculated them are replaced. A pending or running job stays,
and so does one that finished at or after the deploy's cutoff, so a caller
still reading a job that just finished finds it; a later deploy deletes
them. A job of a stored household is never deleted here.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from sqlalchemy import and_, delete, not_, or_

from policyengine_simulation_persistence.tables import HouseholdJob
from policyengine_simulation_persistence.worker_stores.engine import (
    WITHOUT_OBJECT_SYNC,
    SessionOpener,
    StoreSessions,
    open_session_once,
)
from policyengine_simulation_persistence.worker_stores.report_run_store import RunStatus

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from datetime import datetime

    from sqlalchemy.orm import Session, sessionmaker

FINISHED_STATUSES: Final = (RunStatus.SUCCEEDED.value, RunStatus.FAILED.value)


@dataclass(frozen=True)
class DeployedHouseholdVersions:
    """The versions a deployed household function calculates a country with.

    A household job records the same two: its country package's version and
    .py's.
    """

    country_package_version: str
    policyengine_version: str


class InlineHouseholdJobStore:
    """Deletes finished inline household jobs of versions no longer called."""

    def __init__(
        self,
        database_url: str | None = None,
        *,
        session_factory: sessionmaker[Session] | None = None,
        open_session: SessionOpener = open_session_once,
    ) -> None:
        """Use ``session_factory`` if given, else build one from ``database_url``.

        Raises ValueError when neither is given or the URL is invalid.
        """
        self.sessions = StoreSessions.for_store(
            database_url,
            session_factory=session_factory,
            open_session=open_session,
            missing_url_message="inline household job database URL is required",
        )

    def delete_finished_inline_jobs_of_other_versions(
        self,
        deployed_versions: Mapping[str, Sequence[DeployedHouseholdVersions]],
        *,
        completed_before: datetime,
    ) -> int:
        """Delete each inline job finished before a time, not on its country's versions.

        ``deployed_versions`` maps each country to the versions of each
        household function whose jobs are kept; a country it leaves out keeps
        none of its inline jobs that finished before ``completed_before``. A
        job is inline when it names no household.
        Pending and running jobs, jobs that finished at or after
        ``completed_before``, and every job of a stored household, stay.
        Return how many were deleted. Raise ValueError when no country has any
        versions, which would delete every finished inline job.
        """
        if not any(deployed_versions.values()):
            msg = "no deployed household versions were given to keep"
            raise ValueError(msg)
        on_deployed_versions = or_(
            *(
                and_(
                    HouseholdJob.country == country,
                    HouseholdJob.country_package_version
                    == versions.country_package_version,
                    HouseholdJob.policyengine_version == versions.policyengine_version,
                )
                for country, kept_versions in deployed_versions.items()
                for versions in kept_versions
            )
        )
        statement = (
            delete(HouseholdJob)
            .where(
                HouseholdJob.household_id.is_(None),
                HouseholdJob.status.in_(FINISHED_STATUSES),
                HouseholdJob.completed_at < completed_before,
                not_(on_deployed_versions),
            )
            .returning(HouseholdJob.id)
            .execution_options(**WITHOUT_OBJECT_SYNC)
        )
        with self.sessions.transaction(
            "delete_finished_inline_jobs_of_other_versions"
        ) as session:
            return len(session.scalars(statement).all())
