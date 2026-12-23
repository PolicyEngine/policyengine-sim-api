"""What a stored report or simulation calculates, as a re-run reads it.

A re-run (``economy_rerun_records``) first reads the stored record's kind,
country, year, region code, dataset name and each simulation's policy and
dynamic, so the request's catalog version's rows with the same code and name
can be found, and, for a budget window, its newest calculation's years. A
record stored on its region's default dataset names no dataset in its
re-run (``rerun_dataset_name``), so the region's default on the request's
version is read: .py 6.28.9 renamed the US datasets. A
keyed budget window with no calculation yet, as a create without a run
leaves it (D4 · 0), has its years' simulations found by their keys
instead, so its first re-run is its first calculation.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Final, Literal

from sqlalchemy import select
from sqlalchemy.orm import aliased

from policyengine_simulation_persistence.definition_keys import (
    KEY_VERSION,
    EconomyReportDefinition,
)
from policyengine_simulation_persistence.economy_run_records import (
    BUDGET_WINDOW_REPORT_TYPE,
    ECONOMY_REPORT_TYPE,
    SimulationChoice,
)
from policyengine_simulation_persistence.household_report_records import (
    HOUSEHOLD_REPORT_TYPE,
)
from policyengine_simulation_persistence.input_tables import (
    MODEL_NAME_PREFIX,
    Dataset,
    Region,
    TaxBenefitModel,
    TaxBenefitModelVersion,
)
from policyengine_simulation_persistence.keyed_economy_records import REPORT_SIDES
from policyengine_simulation_persistence.keyed_window_records import (
    WindowYearDefinition,
)
from policyengine_simulation_persistence.tables import (
    BudgetWindowRun,
    Report,
    ReportRun,
    Simulation,
    SimulationRun,
    SimulationType,
)

if TYPE_CHECKING:
    from uuid import UUID

    from sqlalchemy import RowMapping
    from sqlalchemy.orm import Session

# What a stored report or simulation calculates, as a re-run tells them apart:
# a single-year economy report or simulation, a budget window, a household
# report or simulation, or anything else, such as a simulation of a filtered
# population.
type RecordKind = Literal["economy", "budget_window", "household", "unsupported"]

# Each report kind a re-run reads, by the ``reports.type`` that names it.
_REPORT_KINDS: Final[dict[str | None, RecordKind]] = {
    ECONOMY_REPORT_TYPE: "economy",
    BUDGET_WINDOW_REPORT_TYPE: "budget_window",
    HOUSEHOLD_REPORT_TYPE: "household",
}


@dataclass(frozen=True)
class SideDefinition:
    """A report side's stored simulation, and its policy and dynamic."""

    simulation_id: UUID
    choice: SimulationChoice


@dataclass(frozen=True)
class ReportDefinition:
    """What a stored report calculates, as a re-run reads it.

    ``region_code`` and ``dataset_name`` are the code and name of the
    report's region and dataset, or None when the report names none (or a
    row it named was deleted). ``baseline`` and ``reform`` are None when the
    report names no such simulation; a budget window's are its first
    year's. A budget window's ``window_years`` are the years of its newest
    budget-window run whose report run names both sides, earliest first.
    A keyed window with no budget-window run, as a create without a run
    leaves it, has each year's simulations found by their keys instead,
    when its stored key is still its own and every year's simulations
    exist; otherwise ``window_years`` is empty. ``household_id`` is the
    report's stored household, or None when it names none.
    ``dataset_is_region_default`` says whether the stored dataset is its
    stored region's default dataset.
    """

    id: UUID
    country: str
    kind: RecordKind
    year: int | None
    region_code: str | None
    dataset_name: str | None
    inputs: dict[str, Any]
    baseline: SideDefinition | None
    reform: SideDefinition | None
    budget_window_size: int | None = None
    window_years: tuple[WindowYearDefinition, ...] = ()
    household_id: UUID | None = None
    # Whether the report was created by key (C1 · 27): its simulations' runs
    # are then shared, whatever report first calculated them.
    keyed: bool = False
    dataset_is_region_default: bool = False

    @property
    def rerun_dataset_name(self) -> str | None:
        """Return the dataset name a re-run of this report requests.

        None when the stored dataset was its stored region's default, so the
        re-run reads that region's default dataset on the requested version:
        .py 6.28.9 renamed the US datasets, and a later version may have no
        dataset of the stored name. Otherwise the stored name, which a
        version without it refuses.
        """
        return None if self.dataset_is_region_default else self.dataset_name


@dataclass(frozen=True)
class SimulationDefinition:
    """What a stored simulation calculates, as a re-run reads it.

    ``country`` comes from the simulation's catalog version's model; it is
    None for a model the service does not name ``policyengine-<country>``.
    ``dataset_is_region_default`` says whether the stored dataset is its
    stored region's default dataset.
    """

    id: UUID
    country: str | None
    kind: RecordKind
    year: int | None
    region_code: str | None
    dataset_name: str | None
    choice: SimulationChoice
    dataset_is_region_default: bool = False

    @property
    def rerun_dataset_name(self) -> str | None:
        """Return the dataset name a re-run of this simulation requests.

        None when the stored dataset was its stored region's default, so the
        re-run reads that region's default dataset on the requested version:
        .py 6.28.9 renamed the US datasets, and a later version may have no
        dataset of the stored name. Otherwise the stored name, which a
        version without it refuses.
        """
        return None if self.dataset_is_region_default else self.dataset_name


def read_report_definition(
    session: Session, report_id: UUID
) -> ReportDefinition | None:
    """Return what the stored report calculates, or None when there is none."""
    region = aliased(Region, name="report_region")
    dataset = aliased(Dataset, name="report_dataset")
    baseline = aliased(Simulation, name="baseline_simulation")
    reform = aliased(Simulation, name="reform_simulation")
    row = (
        session.execute(
            select(
                Report.id,
                Report.country,
                Report.type,
                Report.household_id,
                Report.budget_window_size,
                Report.year,
                Report.inputs,
                Report.key_version,
                Report.definition_key,
                region.code.label("region_code"),
                dataset.name.label("dataset_name"),
                (dataset.id == region.default_dataset_id).label(
                    "dataset_is_region_default"
                ),
                baseline.id.label("baseline_id"),
                baseline.policy_id.label("baseline_policy_id"),
                baseline.dynamic_id.label("baseline_dynamic_id"),
                reform.id.label("reform_id"),
                reform.policy_id.label("reform_policy_id"),
                reform.dynamic_id.label("reform_dynamic_id"),
            )
            .select_from(Report)
            .outerjoin(region, region.id == Report.region_id)
            .outerjoin(dataset, dataset.id == Report.dataset_id)
            .outerjoin(baseline, baseline.id == Report.baseline_simulation_id)
            .outerjoin(reform, reform.id == Report.reform_simulation_id)
            .where(Report.id == report_id)
        )
        .mappings()
        .one_or_none()
    )
    if row is None:
        return None
    kind = _report_kind(row["type"], row["household_id"], row["budget_window_size"])
    definition = ReportDefinition(
        id=row["id"],
        country=row["country"],
        kind=kind,
        year=row["year"],
        region_code=row["region_code"],
        dataset_name=row["dataset_name"],
        inputs=row["inputs"],
        baseline=_side(row, "baseline"),
        reform=_side(row, "reform"),
        budget_window_size=row["budget_window_size"],
        household_id=row["household_id"],
        keyed=row["key_version"] is not None,
        # Null, so False, when the report names no region or no dataset.
        dataset_is_region_default=row["dataset_is_region_default"] is True,
    )
    if kind != "budget_window":
        return definition
    # Whether it has a window run is read first: a window run another request
    # commits after this read is joined by the re-run, on the same years.
    window_years = (
        _window_years(session, report_id)
        if _has_window_run(session, report_id)
        else _window_years_by_key(session, definition, row)
    )
    return replace(definition, window_years=window_years)


def _has_window_run(session: Session, report_id: UUID) -> bool:
    """Return whether the report has any budget-window run."""
    return (
        session.execute(
            select(BudgetWindowRun.id).where(BudgetWindowRun.report_id == report_id)
        ).first()
        is not None
    )


def _window_years_by_key(
    session: Session, definition: ReportDefinition, row: RowMapping
) -> tuple[WindowYearDefinition, ...]:
    """Return a keyed window's years, each year's simulations found by key.

    Empty unless the report's stored key is the key its stored fields give,
    on this release's key version, and every year's simulations exist.
    """
    key_definition = _window_key_definition(definition)
    if (
        key_definition is None
        or row["key_version"] != KEY_VERSION
        or row["definition_key"] != key_definition.definition_key
        or key_definition.budget_window_size is None
    ):
        return ()
    years = range(
        key_definition.year, key_definition.year + key_definition.budget_window_size
    )
    keys = {
        (year, side): key_definition.simulation(side, year=year).definition_key
        for year in years
        for side in REPORT_SIDES
    }
    # Each row is a (definition key, simulation ID) pair.
    found = dict(
        session.execute(
            select(Simulation.definition_key, Simulation.id).where(
                Simulation.key_version == KEY_VERSION,
                Simulation.definition_key.in_(set(keys.values())),
            )
        )
        .tuples()
        .all()
    )
    if not set(keys.values()) <= set(found):
        return ()
    return tuple(
        WindowYearDefinition(
            year=year,
            baseline_simulation_id=found[keys[year, "baseline"]],
            reform_simulation_id=found[keys[year, "reform"]],
        )
        for year in years
    )


def _window_key_definition(
    definition: ReportDefinition,
) -> EconomyReportDefinition | None:
    """Return the key definition a window's stored fields give, or None.

    None when a field the key names is missing. The SPM selection is the
    one the report stores (``reports.inputs``).
    """
    if (
        definition.year is None
        or definition.budget_window_size is None
        or definition.region_code is None
        or definition.dataset_name is None
        or definition.baseline is None
        or definition.reform is None
    ):
        return None
    return EconomyReportDefinition(
        country=definition.country,
        baseline=definition.baseline.choice,
        reform=definition.reform.choice,
        dataset_name=definition.dataset_name,
        region_code=definition.region_code,
        year=definition.year,
        budget_window_size=definition.budget_window_size,
        spm=(definition.inputs or {}).get("spm"),
    )


def _window_years(
    session: Session, report_id: UUID
) -> tuple[WindowYearDefinition, ...]:
    """Return the years of the report's newest budget-window run, earliest first.

    A year whose report run names no reform is left out.
    """
    newest_window_run = (
        select(BudgetWindowRun.id)
        .where(BudgetWindowRun.report_id == report_id)
        .order_by(BudgetWindowRun.created_at.desc(), BudgetWindowRun.id.desc())
        .limit(1)
        .scalar_subquery()
    )
    baseline_run = aliased(SimulationRun, name="baseline_run")
    reform_run = aliased(SimulationRun, name="reform_run")
    rows = session.execute(
        select(
            ReportRun.year,
            baseline_run.simulation_id.label("baseline_simulation_id"),
            reform_run.simulation_id.label("reform_simulation_id"),
        )
        .select_from(ReportRun)
        .join(baseline_run, baseline_run.id == ReportRun.baseline_simulation_run_id)
        .join(reform_run, reform_run.id == ReportRun.reform_simulation_run_id)
        .where(ReportRun.budget_window_run_id == newest_window_run)
        .order_by(ReportRun.year)
    )
    return tuple(
        WindowYearDefinition(
            year=row.year,
            baseline_simulation_id=row.baseline_simulation_id,
            reform_simulation_id=row.reform_simulation_id,
        )
        for row in rows
    )


def _report_kind(
    report_type: str | None, household_id: UUID | None, budget_window_size: int | None
) -> RecordKind:
    """Return the report's kind, as its ``type`` names it.

    A type that disagrees with the report's window size or household is
    ``unsupported``, so it is not re-run: a budget window stored before sim
    wrote ``budget_window`` still names ``economy`` until API v1's revision
    rewrites it, and that revision's check then keeps every row agreeing.
    """
    kind = _REPORT_KINDS.get(report_type, "unsupported")
    names_a_window = budget_window_size is not None
    names_a_household = household_id is not None
    if (kind == "budget_window") != names_a_window or (
        (kind == "household") != names_a_household
    ):
        return "unsupported"
    return kind


def _side(
    row: RowMapping, side: Literal["baseline", "reform"]
) -> SideDefinition | None:
    simulation_id = row[f"{side}_id"]
    if simulation_id is None:
        return None
    return SideDefinition(
        simulation_id=simulation_id,
        choice=SimulationChoice(
            policy_id=row[f"{side}_policy_id"], dynamic_id=row[f"{side}_dynamic_id"]
        ),
    )


def read_simulation_definition(
    session: Session, simulation_id: UUID
) -> SimulationDefinition | None:
    """Return what the stored simulation calculates, or None when there is none."""
    row = (
        session.execute(
            select(
                Simulation.id,
                Simulation.simulation_type,
                Simulation.filter_field,
                Simulation.year,
                Simulation.policy_id,
                Simulation.dynamic_id,
                TaxBenefitModel.name.label("model_name"),
                Region.code.label("region_code"),
                Dataset.name.label("dataset_name"),
                (Dataset.id == Region.default_dataset_id).label(
                    "dataset_is_region_default"
                ),
            )
            .select_from(Simulation)
            .join(
                TaxBenefitModelVersion,
                TaxBenefitModelVersion.id == Simulation.tax_benefit_model_version_id,
            )
            .join(
                TaxBenefitModel,
                TaxBenefitModel.id == TaxBenefitModelVersion.model_id,
            )
            .outerjoin(Region, Region.id == Simulation.region_id)
            .outerjoin(Dataset, Dataset.id == Simulation.dataset_id)
            .where(Simulation.id == simulation_id)
        )
        .mappings()
        .one_or_none()
    )
    if row is None:
        return None
    model_name: str = row["model_name"]
    simulation_type = SimulationType(row["simulation_type"])
    kind: RecordKind = (
        "household"
        if simulation_type is SimulationType.HOUSEHOLD
        else "economy"
        if row["filter_field"] is None
        else "unsupported"
    )
    return SimulationDefinition(
        id=row["id"],
        country=model_name.removeprefix(MODEL_NAME_PREFIX)
        if model_name.startswith(MODEL_NAME_PREFIX)
        else None,
        kind=kind,
        year=row["year"],
        region_code=row["region_code"],
        dataset_name=row["dataset_name"],
        choice=SimulationChoice(
            policy_id=row["policy_id"], dynamic_id=row["dynamic_id"]
        ),
        # Null, so False, when the simulation names no region or no dataset.
        dataset_is_region_default=row["dataset_is_region_default"] is True,
    )
