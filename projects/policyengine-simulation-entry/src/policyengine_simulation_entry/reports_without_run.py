"""Find or create a report and its simulations by key, without a run (D4 · 0).

API v1's one-time migration creates each saved report's report this way:
the migration starts no calculation, and app v3 starts a report's first run
when someone opens it (``POST /reports/{report_id}/runs``). A create
without a run takes ``POST /reports``' steps up to its write: it reads the
v2 version manifest's default worker, then the catalog rows for that
worker's .py version and each side's values, so it refuses what
``POST /reports`` refuses, with the same codes, before anything is written.
It then finds or creates, in one transaction, the report and its
simulations (a budget window's: every year's) by the keys ``POST /reports``
uses, and nothing else: no run, no cliff calculation and no Modal call. A
report found keeps whatever runs it has. A later ``POST /reports`` or
re-run of the same report finds the same rows and creates its run.

A request asking for cliffs is refused (422 ``cliffs_not_available``)
before anything is read: cliffs are a simulation run's calculation, and
there is none.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal, Protocol

from policyengine_simulation_entry.budget_window_api_models import (
    BudgetWindowReportRequest,
)
from policyengine_simulation_entry.budget_window_submissions import (
    BudgetWindowRuns,
    ReportSubmissionService,
)
from policyengine_simulation_entry.economy_submission_errors import (
    EconomySubmissionUnprocessableError,
    UnprocessableReason,
)
from policyengine_simulation_entry.household_report_submissions import (
    HouseholdReports,
    HouseholdReportSubmissionService,
)
from policyengine_simulation_entry.report_without_run_api_models import (
    ReportWithoutRunCreated,
    ReportWithoutRunYear,
)

if TYPE_CHECKING:
    from policyengine_simulation_persistence import (
        FoundBudgetWindowWithoutRun,
        FoundReportWithoutRun,
        KeyedBudgetWindowWithoutRun,
        KeyedEconomyReportWithoutRun,
        KeyedHouseholdReportWithoutRun,
    )

    from policyengine_simulation_entry.economy_api_models import EconomyReportRequest
    from policyengine_simulation_entry.household_report_api_models import (
        HouseholdReportRequest,
    )


class ReportsWithoutRunRuns(BudgetWindowRuns, Protocol):
    """The economy store's reads and writes, with creates without a run."""

    def find_or_create_report_without_run(
        self, report: KeyedEconomyReportWithoutRun
    ) -> FoundReportWithoutRun:
        """Find the report and its simulations by key, or create them, with no run."""
        ...

    def find_or_create_budget_window_without_run(
        self, window: KeyedBudgetWindowWithoutRun
    ) -> FoundBudgetWindowWithoutRun:
        """Find a window and each year's simulations by key, or create them."""
        ...


class HouseholdReportsWithoutRun(HouseholdReports, Protocol):
    """The household report reads and writes, with a create without a run."""

    def find_or_create_report_without_run(
        self, report: KeyedHouseholdReportWithoutRun
    ) -> FoundReportWithoutRun:
        """Find the report and its simulations by key, or create them, with no run."""
        ...


def refuse_cliffs_without_run(request: EconomyReportRequest) -> None:
    """Refuse a report without a run that asks for cliffs (422)."""
    if not request.include_cliffs:
        return
    raise EconomySubmissionUnprocessableError(
        code="cliffs_not_available",
        reasons=(
            UnprocessableReason(
                loc=("body", "include_cliffs"),
                msg=(
                    "A report created without a run calculates no cliff "
                    "impacts. Send include_cliffs: false."
                ),
                type="cliffs_not_available",
            ),
        ),
    )


def report_without_run_created(
    found: FoundReportWithoutRun,
    report_type: Literal["economy", "household"],
) -> ReportWithoutRunCreated:
    """Answer the report and simulations a create without a run ended on."""
    return ReportWithoutRunCreated(
        report_id=found.report_id,
        report_type=report_type,
        baseline_simulation_id=found.baseline_simulation_id,
        reform_simulation_id=found.reform_simulation_id,
    )


def window_without_run_created(
    found: FoundBudgetWindowWithoutRun,
) -> ReportWithoutRunCreated:
    """Answer the window and each year's simulations a create ended on."""
    first_year = found.years[0]
    return ReportWithoutRunCreated(
        report_id=found.report_id,
        report_type="budget_window",
        baseline_simulation_id=first_year.baseline_simulation_id,
        reform_simulation_id=first_year.reform_simulation_id,
        years=[
            ReportWithoutRunYear(
                year=year.year,
                baseline_simulation_id=year.baseline_simulation_id,
                reform_simulation_id=year.reform_simulation_id,
            )
            for year in found.years
        ],
    )


class ReportWithoutRunService[Store: ReportsWithoutRunRuns = ReportsWithoutRunRuns](
    ReportSubmissionService[Store]
):
    """Create economy and budget-window reports, with or without a run.

    ``Store`` is the store's type, as for ``EconomySubmissionService``.
    """

    async def create_report_without_run(
        self, request: EconomyReportRequest | BudgetWindowReportRequest
    ) -> ReportWithoutRunCreated:
        """Find or create the report and its simulations by key, starting nothing.

        Raise EconomySubmissionUnprocessableError (422) for a request asking
        for cliffs, before anything is read; otherwise the errors
        ``submit_report`` raises before writing anything, and
        EconomySubmissionOutcomeUnknownError (500) when the create's commit
        failed after its rows were inserted.
        """
        if isinstance(request, BudgetWindowReportRequest):
            window = (await self._prepare_budget_window(request)).window
            found_window = await self._create(
                "report",
                lambda: self._store.find_or_create_budget_window_without_run(
                    window.without_run
                ),
            )
            return window_without_run_created(found_window)
        refuse_cliffs_without_run(request)
        report = (await self._prepare_report(request)).keyed
        found = await self._create(
            "report",
            lambda: self._store.find_or_create_report_without_run(report.without_run),
        )
        return report_without_run_created(found, "economy")


class HouseholdReportWithoutRunService[
    Store: HouseholdReportsWithoutRun = HouseholdReportsWithoutRun
](HouseholdReportSubmissionService[Store]):
    """Create household reports, with or without a run."""

    async def create_report_without_run(
        self, request: HouseholdReportRequest
    ) -> ReportWithoutRunCreated:
        """Find or create the report and its simulations by key, starting nothing.

        Raise the errors ``submit_report`` raises before writing anything,
        and EconomySubmissionOutcomeUnknownError (500) when the create's
        commit failed after its rows were inserted.
        """
        report = (await self._prepare_report(request)).report
        found = await self._create(
            lambda: self._store.find_or_create_report_without_run(report.without_run)
        )
        return report_without_run_created(found, "household")
