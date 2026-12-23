"""Rows for the economy simulation and report tests.

The catalog rows a request names are the Public API's, inserted as the
superuser. A stored simulation, report and their runs are written as the
superuser too, through the service tables' models: the service's role can
neither mark a run succeeded nor record its output. None of them has a
definition key, as a record the service created before keys has none.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid4

from policyengine_simulation_persistence import (
    EconomyPopulation,
    Report,
    ReportRun,
    ReportRunStatus,
    RunVersions,
    Simulation,
    SimulationChoice,
    SimulationRun,
    SimulationStatus,
    SimulationType,
)
from public_api_rows import (
    CatalogVersion,
    insert_catalog_version,
    insert_dataset,
    insert_model,
    insert_region,
)
from sqlalchemy import insert

if TYPE_CHECKING:
    from sqlalchemy import Connection

POLICYENGINE_VERSION = "6.17.1"
COUNTRY_PACKAGE_VERSION = "1.764.6"
VERSIONS = RunVersions(
    country_package_version=COUNTRY_PACKAGE_VERSION,
    policyengine_version=POLICYENGINE_VERSION,
)
# The versions of a release after ``VERSIONS``, with its own catalog version.
LATER_POLICYENGINE_VERSION = "6.18.0"
LATER_VERSIONS = RunVersions(
    country_package_version="1.770.0",
    policyengine_version=LATER_POLICYENGINE_VERSION,
)
OUTPUT_BUCKET_PREFIX = "gs://policyengine-v2-simulation-outputs-staging/"
CURRENT_LAW = SimulationChoice(policy_id=None, dynamic_id=None)
OPTIONS: dict[str, Any] = {"include_cliffs": False}
COMPLETED_AT = datetime(2026, 11, 1, tzinfo=UTC)


@dataclass(frozen=True)
class EconomyCatalog:
    """A country's catalog version, with one dataset and one region using it."""

    catalog: CatalogVersion
    dataset_id: UUID
    region_id: UUID

    def population(self, *, year: int = 2026) -> EconomyPopulation:
        """Return the population a request for the region and year uses."""
        return EconomyPopulation(
            tax_benefit_model_version_id=self.catalog.version_id,
            region_id=self.region_id,
            dataset_id=self.dataset_id,
            year=year,
        )


def insert_economy_catalog(
    connection: Connection,
    *,
    country: str = "us",
    parameter_names: tuple[str, ...] = (),
) -> EconomyCatalog:
    """Insert the country's model, a catalog version, a dataset and a region."""
    return _insert_catalog_rows(
        connection,
        country=country,
        model_id=insert_model(connection, country),
        policyengine_version=POLICYENGINE_VERSION,
        parameter_names=parameter_names,
    )


def insert_later_catalog(
    connection: Connection,
    economy: EconomyCatalog,
    *,
    policyengine_version: str = LATER_POLICYENGINE_VERSION,
    parameter_names: tuple[str, ...] = (),
    dataset_name: str | None = None,
) -> EconomyCatalog:
    """Insert a later catalog version of ``economy``'s model.

    It has a region with the same code as ``economy``'s, as a release
    publishing the next .py version's catalog would, whose default dataset
    has the same name as ``economy``'s unless ``dataset_name`` names another,
    as .py 6.28.9 renamed the US datasets.
    """
    return _insert_catalog_rows(
        connection,
        country=economy.catalog.country,
        model_id=economy.catalog.model_id,
        policyengine_version=policyengine_version,
        parameter_names=parameter_names,
        dataset_name=dataset_name,
    )


def _insert_catalog_rows(  # noqa: PLR0913  # the catalog's rows and what else it may name
    connection: Connection,
    *,
    country: str,
    model_id: UUID,
    policyengine_version: str,
    parameter_names: tuple[str, ...],
    dataset_name: str | None = None,
) -> EconomyCatalog:
    catalog = insert_catalog_version(
        connection,
        country=country,
        model_id=model_id,
        policyengine_version=policyengine_version,
        parameter_names=parameter_names,
    )
    dataset_id = insert_dataset(
        connection, catalog, dataset_name or f"populace_{country}_2024"
    )
    region_id = insert_region(
        connection, catalog, country, default_dataset_id=dataset_id
    )
    return EconomyCatalog(catalog=catalog, dataset_id=dataset_id, region_id=region_id)


def insert_uk_area_regions(
    connection: Connection,
    catalog: CatalogVersion,
    *,
    constituency_dataset_id: UUID,
    local_authority_dataset_id: UUID,
) -> None:
    """Insert two constituencies and a local authority, each using its dataset."""
    for code in ("constituency/Aldershot", "constituency/Cardiff West"):
        insert_region(
            connection,
            catalog,
            code,
            default_dataset_id=constituency_dataset_id,
            region_type="constituency",
        )
    insert_region(
        connection,
        catalog,
        "local_authority/Cardiff",
        default_dataset_id=local_authority_dataset_id,
        region_type="local_authority",
    )


@dataclass(frozen=True)
class StoredRun:
    """A simulation and one of its runs, as stored."""

    simulation_id: UUID
    simulation_run_id: UUID


@dataclass(frozen=True)
class RunShape:
    """What a stored economy simulation and its run hold.

    A succeeded run records an output file in the output bucket. ``forced``
    marks a forced re-run's run.
    """

    choice: SimulationChoice = CURRENT_LAW
    status: SimulationStatus = SimulationStatus.SUCCEEDED
    versions: RunVersions = VERSIONS
    forced: bool = False


def insert_simulation_run(
    connection: Connection,
    population: EconomyPopulation,
    shape: RunShape | None = None,
) -> StoredRun:
    """Insert an economy simulation and one run of it, as the superuser."""
    shape = shape or RunShape()
    simulation_id = uuid4()
    connection.execute(
        insert(Simulation).values(
            id=simulation_id,
            simulation_type=SimulationType.ECONOMY,
            dataset_id=population.dataset_id,
            policy_id=shape.choice.policy_id,
            dynamic_id=shape.choice.dynamic_id,
            tax_benefit_model_version_id=population.tax_benefit_model_version_id,
            region_id=population.region_id,
            year=population.year,
        )
    )
    return insert_run_of(connection, simulation_id, population, shape)


def insert_run_of(
    connection: Connection,
    simulation_id: UUID,
    population: EconomyPopulation,
    shape: RunShape | None = None,
) -> StoredRun:
    """Insert a run of a stored simulation on ``population``, as the superuser.

    ``shape.choice`` is ignored: the run keeps its simulation's policy.
    """
    shape = shape or RunShape()
    run_id = uuid4()
    finished = shape.status in {SimulationStatus.SUCCEEDED, SimulationStatus.FAILED}
    succeeded = shape.status is SimulationStatus.SUCCEEDED
    connection.execute(
        insert(SimulationRun).values(
            id=run_id,
            simulation_id=simulation_id,
            year=population.year,
            tax_benefit_model_version_id=population.tax_benefit_model_version_id,
            country_package_version=shape.versions.country_package_version,
            policyengine_version=shape.versions.policyengine_version,
            dataset_id=population.dataset_id,
            region_id=population.region_id,
            status=shape.status,
            completed_at=COMPLETED_AT if finished else None,
            output_uri=(
                f"{OUTPUT_BUCKET_PREFIX}outputs/{run_id}.parquet" if succeeded else None
            ),
            output_sha256="d" * 64 if succeeded else None,
            forced=shape.forced,
        )
    )
    return StoredRun(simulation_id=simulation_id, simulation_run_id=run_id)


@dataclass(frozen=True)
class ReportRunOutcome:
    """How a stored report run ended, its versions, and its options."""

    status: ReportRunStatus = ReportRunStatus.SUCCEEDED
    inputs: dict[str, Any] | None = None
    error_message: str | None = None
    versions: RunVersions = VERSIONS


def insert_report_run_naming(
    connection: Connection,
    economy: EconomyCatalog,
    compared: tuple[StoredRun, StoredRun],
    outcome: ReportRunOutcome | None = None,
) -> UUID:
    """Insert a report comparing the two runs, and a run of it, as the superuser.

    ``compared`` holds the baseline's run, then the reform's. Return the
    report run's ID.
    """
    outcome = outcome or ReportRunOutcome()
    report_id = insert_report_of(connection, economy, compared, inputs=outcome.inputs)
    return insert_report_run_of(connection, report_id, compared, outcome)


def insert_report_of(  # noqa: PLR0913  # the report's sides and what else it may set
    connection: Connection,
    economy: EconomyCatalog,
    compared: tuple[StoredRun, StoredRun],
    *,
    inputs: dict[str, Any] | None = None,
    budget_window_size: int | None = None,
    household_id: UUID | None = None,
    report_type: str = "economy",
) -> UUID:
    """Insert an economy report naming the two runs' simulations, as the superuser.

    ``compared`` holds the baseline's run, then the reform's. The report is
    on ``economy``'s region and dataset in 2026, with ``report_type`` in its
    ``type``. Return its ID.
    """
    baseline, reform = compared
    report_id = uuid4()
    connection.execute(
        insert(Report).values(
            id=report_id,
            country=economy.catalog.country,
            type=report_type,
            tax_benefit_model_id=economy.catalog.model_id,
            baseline_simulation_id=baseline.simulation_id,
            reform_simulation_id=reform.simulation_id,
            household_id=household_id,
            dataset_id=economy.dataset_id,
            region_id=economy.region_id,
            year=2026,
            inputs=OPTIONS if inputs is None else inputs,
            budget_window_size=budget_window_size,
        )
    )
    return report_id


def insert_report_run_of(
    connection: Connection,
    report_id: UUID,
    compared: tuple[StoredRun, StoredRun],
    outcome: ReportRunOutcome | None = None,
) -> UUID:
    """Insert a run of a stored report comparing the two runs, as the superuser.

    Return the report run's ID; ``outcome.inputs`` is ignored.
    """
    outcome = outcome or ReportRunOutcome()
    baseline, reform = compared
    run_id = uuid4()
    finished = outcome.status in {ReportRunStatus.SUCCEEDED, ReportRunStatus.FAILED}
    connection.execute(
        insert(ReportRun).values(
            id=run_id,
            report_id=report_id,
            baseline_simulation_run_id=baseline.simulation_run_id,
            reform_simulation_run_id=reform.simulation_run_id,
            country_package_version=outcome.versions.country_package_version,
            policyengine_version=outcome.versions.policyengine_version,
            status=outcome.status,
            completed_at=COMPLETED_AT if finished else None,
            error_message=outcome.error_message,
        )
    )
    return run_id


@dataclass(frozen=True)
class PendingReport:
    """A stored report whose first run, and both its new simulation runs, wait.

    Every run is ``pending`` with no Modal call ID, as the service left a
    report it had just created.
    """

    report_id: UUID
    report_run_id: UUID
    baseline: StoredRun
    reform: StoredRun

    @property
    def simulation_run_ids(self) -> tuple[UUID, UUID]:
        """Return the baseline's simulation run, then the reform's."""
        return (self.baseline.simulation_run_id, self.reform.simulation_run_id)


def insert_pending_report(
    connection: Connection, economy: EconomyCatalog
) -> PendingReport:
    """Insert a current-law report and its first run, all runs pending."""
    population = economy.population()
    pending = RunShape(status=SimulationStatus.PENDING)
    baseline = insert_simulation_run(connection, population, pending)
    reform = insert_simulation_run(connection, population, pending)
    report_id = insert_report_of(connection, economy, (baseline, reform))
    report_run_id = insert_report_run_of(
        connection,
        report_id,
        (baseline, reform),
        ReportRunOutcome(status=ReportRunStatus.PENDING),
    )
    return PendingReport(
        report_id=report_id,
        report_run_id=report_run_id,
        baseline=baseline,
        reform=reform,
    )
