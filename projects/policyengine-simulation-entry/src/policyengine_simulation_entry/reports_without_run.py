"""Find or create a report and its simulations by key, without a run (D4 · 0).

API v1's one-time migration creates each saved report's report this way:
the migration starts no calculation, and app v3 starts a report's first run
when someone opens it (``POST /reports/{report_id}/runs``). A create
without a run takes ``POST /reports``' steps up to its write, through the
same code: it finds the v2 worker of the .py version the request names, or
the default one (``requested_versions``), reads the
catalog rows for that worker's .py version and each side's values, and
checks what ``POST /reports`` checks before writing (a budget window's
first year's calculation input, a household report's household contract
requests), so it refuses what ``POST /reports`` refuses, with the same
codes, before anything is written. It then finds or creates, in one
transaction, the report and its simulations (a budget window's: every
year's) by the keys ``POST /reports`` uses, and nothing else: no run, no
cliff calculation and no Modal call. A report found keeps whatever runs it
has. A later ``POST /reports`` or re-run of the same report finds the same
rows and creates its run.

A request asking for cliffs is refused (422 ``cliffs_not_available``)
before anything is read: cliffs are a simulation run's calculation, and
there is none. So is a household report listing ``variables`` (422
``variables_not_available``): each simulation run records the list, and
the report's first run lists its own.

The services are built apart from those that create runs
(``economy_reports_without_run_for``, ``household_reports_without_run_for``),
so the route and this module can be removed without touching them once the
migration has finished.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal, Protocol

from policyengine_simulation_persistence import EconomyRunStore, HouseholdReportStore
from policyengine_simulation_persistence.worker_stores import BudgetWindowStore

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
from policyengine_simulation_entry.economy_submissions import ServiceSettings
from policyengine_simulation_entry.economy_workers import (
    ManifestEconomyWorkers,
    ModalEconomyRunCaller,
)
from policyengine_simulation_entry.household_report_submissions import (
    HouseholdReports,
    HouseholdReportSubmissionService,
)
from policyengine_simulation_entry.household_workers import (
    ManifestHouseholdWorkers,
    ModalHouseholdFunctionCaller,
)
from policyengine_simulation_entry.report_without_run_api_models import (
    ReportWithoutRunCreated,
    ReportWithoutRunYear,
)
from policyengine_simulation_entry.simulation_database import SimulationDatabase

if TYPE_CHECKING:
    from policyengine_simulation_persistence import (
        FoundBudgetWindowWithoutRun,
        FoundReportWithoutRun,
        KeyedBudgetWindowWithoutRun,
        KeyedEconomyReportWithoutRun,
        KeyedHouseholdReportWithoutRun,
    )

    from policyengine_simulation_entry.config import Settings
    from policyengine_simulation_entry.economy_api_models import EconomyReportRequest
    from policyengine_simulation_entry.household_report_api_models import (
        HouseholdReportRequest,
    )
    from policyengine_simulation_entry.simulation_database import (
        SimulationDatabaseConnection,
    )

# Each statement's limit, as the services that create runs set it.
STATEMENT_TIMEOUT_MILLISECONDS = 5_000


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


def refuse_variables_without_run(request: HouseholdReportRequest) -> None:
    """Refuse a household report without a run that lists variables (422)."""
    if request.variables is None:
        return
    raise EconomySubmissionUnprocessableError(
        code="variables_not_available",
        reasons=(
            UnprocessableReason(
                loc=("body", "variables"),
                msg=(
                    "A report created without a run calculates no variables. "
                    "Leave variables out, and list them on the report's first run."
                ),
                type="variables_not_available",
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
        self,
        request: EconomyReportRequest | BudgetWindowReportRequest,
        *,
        request_id: str,
    ) -> ReportWithoutRunCreated:
        """Find or create the report and its simulations by key, starting nothing.

        ``request_id`` is the call's, with which a budget window's first
        year's calculation input is checked, as ``POST /reports`` checks it.
        Raise EconomySubmissionUnprocessableError (422) for a request asking
        for cliffs, before anything is read; otherwise the errors
        ``submit_report`` and ``submit_budget_window`` raise before writing
        anything, and EconomySubmissionOutcomeUnknownError (500) when the
        create's commit failed after its rows were inserted.
        """
        if isinstance(request, BudgetWindowReportRequest):
            prepared = await self._prepare_budget_window(request, request_id=request_id)
            window = prepared.window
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

        Raise EconomySubmissionUnprocessableError (422) for a request listing
        variables, before anything is read; otherwise the errors
        ``submit_report`` raises before writing anything, and
        EconomySubmissionOutcomeUnknownError (500) when the create's commit
        failed after its rows were inserted.
        """
        refuse_variables_without_run(request)
        report = (await self._prepare_report(request)).report
        found = await self._create(
            lambda: self._store.find_or_create_report_without_run(report.without_run)
        )
        return report_without_run_created(found, "household")


def economy_reports_without_run_for(
    settings: Settings, database: SimulationDatabaseConnection | None
) -> ReportWithoutRunService | None:
    """Build the economy and budget-window service without a run, when configured.

    It needs what the economy submission service does, the simulation
    database and the v2 Modal environment, whose version manifest lists the
    workers; without them the route answers 503. It starts no Modal
    call, though it takes the caller and window store its base service
    does. Nothing is read until the first request.
    """
    if not settings.economy_runs_configured or not isinstance(
        database, SimulationDatabase
    ):
        return None
    return ReportWithoutRunService(
        windows=BudgetWindowStore(session_factory=database.session_factory),
        store=EconomyRunStore.from_session_factory(
            database.session_factory,
            statement_timeout_milliseconds=STATEMENT_TIMEOUT_MILLISECONDS,
        ),
        workers=ManifestEconomyWorkers.from_modal(
            manifest_name=settings.v2_manifest_name,
            environment=settings.v2_modal_environment,
        ),
        caller=ModalEconomyRunCaller(settings.v2_modal_environment),
        settings=ServiceSettings(
            environment=settings.environment,
            modal_environment=settings.v2_modal_environment,
        ),
    )


def household_reports_without_run_for(
    settings: Settings, database: SimulationDatabaseConnection | None
) -> HouseholdReportWithoutRunService | None:
    """Build the household report service without a run, when configured.

    It needs what the household report service does; without it household
    reports answer 503. Nothing is read until the first request.
    """
    if not settings.household_calculations_configured or not isinstance(
        database, SimulationDatabase
    ):
        return None
    return HouseholdReportWithoutRunService(
        store=HouseholdReportStore.from_session_factory(
            database.session_factory,
            statement_timeout_milliseconds=STATEMENT_TIMEOUT_MILLISECONDS,
        ),
        workers=ManifestHouseholdWorkers.from_modal(
            manifest_name=settings.v2_manifest_name,
            environment=settings.v2_modal_environment,
        ),
        caller=ModalHouseholdFunctionCaller(settings.v2_modal_environment),
    )
