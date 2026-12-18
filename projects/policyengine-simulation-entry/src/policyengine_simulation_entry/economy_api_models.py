"""Request and response models of the economy simulation and report routes.

The Public API names a region of the country's catalog by code, and each
simulation's stored policy and dynamic by ID; the Simulation Entrypoint
reads them, and the dataset the catalog gives the region, from the Public
API's tables itself, and calculates on the v2 worker of the .py version the
request names, or on the v2 version manifest's default worker when it names
none (``requested_versions``). No request names a dataset: only a UK-wide or
nation report may choose the bundle's local-area dataset instead
(``data_source``). No request names a record ID: the service chooses every ID.

Answers the Public API reads:

- 201 with the created record's ID and its first run's ID, or, for a
  re-run, the record's ID and its new run's ID; for a report asking for
  cliffs, also each side's cliff calculation and its status;
- 400 with ``code`` and ``detail``: one of ``CallerRowRefusalCode`` when
  the region, dataset or a dynamic the request names (or, for a re-run, the
  stored record names) does not exist, or another code for the service's own
  state, such as a catalog version missing while a release deploys. Nothing
  is written;
- 404 ``unknown_report`` or ``unknown_simulation`` when a re-run names no
  stored record;
- 409 with ``code`` and ``detail``, ``rerun_not_supported``, for a stored
  record this service does not re-run. Nothing is written. No re-run is
  refused while a run is under way: an unforced one joins it, and a forced
  one is an extra run;
- 422 when the request's fields, or the stored values it names, cannot be
  calculated. Nothing is written;
- 503 with ``code`` and ``detail`` when the service cannot answer now. Only
  ``modal_call_refused`` follows a write, and it names the record created
  or re-run (``report_id`` or ``simulation_id``), whose new run was failed,
  and for a re-run that run (``run_id``);
- 500 with ``code`` ``internal_error``, possibly after a write: an
  unexpected failure, or a commit that failed after the rows were inserted.

``detail`` never holds an exception's text, and ``code`` is a fixed
identifier.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from policyengine_simulation_contract.household_execution import ListedVariables
from policyengine_simulation_contract.installed_bundle import CountryId
from policyengine_simulation_contract.local_area_breakdown import UK_NATION_REGIONS
from policyengine_simulation_contract.spm import SPMSelection
from policyengine_simulation_persistence import ReportRunStatus, SimulationStatus
from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    ValidationInfo,
    field_validator,
)
from pydantic.json_schema import SkipJsonSchema

from policyengine_simulation_entry.requested_versions import (
    RequestedVersionsRefusalCode,
    VersionedRequest,
)

# The bounds the tables accept.
SimulationYear = Annotated[int, Field(ge=1900, le=2200, description="The year")]
CatalogKey = Annotated[str, Field(min_length=1, max_length=255, pattern=r"^\S+$")]
ReportLabel = Annotated[str, Field(min_length=1, max_length=255)]
ReportDescription = Annotated[str, Field(max_length=10_000)]


def _refuse_nul_characters(names: tuple[str, ...]) -> tuple[str, ...]:
    """Refuse a name with a NUL character, which a database text value can't hold."""
    if any("\x00" in name for name in names):
        msg = "variable names must not contain NUL characters"
        raise ValueError(msg)
    return names


# The variables a household report's runs calculate: at least one, each named
# once, none with a NUL character. Without a list, each run calculates every
# variable.
ReportVariables = Annotated[
    ListedVariables, Field(min_length=1), AfterValidator(_refuse_nul_characters)
]
# The one data source a report may ask for: the bundle's local-area dataset,
# on which a UK-wide or nation report also calculates its constituency and
# local-authority impacts.
LOCAL_AREA_DATA_SOURCE = "local_area_dataset"
LocalAreaDataSource = Literal["local_area_dataset"]
# The regions whose reports may run on the local-area dataset.
LOCAL_AREA_DATA_SOURCE_REGIONS = frozenset({"uk", *UK_NATION_REGIONS})
# A report's name and description are accepted and not stored: each user's
# saved report in the Public API holds them (C1 · 24's answer 6).
LABEL_NOT_STORED = (
    "The report's name, accepted for the Public API's callers and not stored: "
    "each user's saved report holds it."
)
DESCRIPTION_NOT_STORED = (
    "The report's description, accepted and not stored, as the label is."
)

# Why a request is refused (400), naming a row the caller chose that doesn't
# exist, or the region's dataset: the Public API answers these as its caller's
# error. On a re-run they name the stored record's own region, dataset or
# dynamic, which the worker's catalog version lacks or which was deleted. A
# dynamic stored for another country is refused as one that doesn't exist.
CallerRowRefusalCode = Literal["unknown_region", "unknown_dataset", "unknown_dynamic"]
# Why a request is refused (400) for the service's own state, or a row the
# Public API checks before asking. On a report's re-run, ``unknown_policy`` and
# ``missing_reference`` name the stored report's own policy or simulation.
ServiceStateRefusalCode = Literal[
    # The country has no catalog version for the worker's .py version.
    "unknown_catalog_version",
    "unknown_policy",
    # The worker cannot calculate the country's economy runs.
    "no_economy_worker",
    # The worker's bundle lacks the region's default dataset.
    "dataset_not_in_bundle",
    # The database refused a row: a row it names was deleted after the reads.
    "missing_reference",
    # A household report's household is not one of the country's.
    "unknown_household",
    # The worker has no household function for the country.
    "no_household_function",
    # The worker's coordinator runs no local-area report runs of the input
    # this service sends.
    "local_areas_unsupported",
    # The catalog version's constituency and local-authority regions don't
    # all use the dataset the worker calculates local areas on.
    "local_area_dataset_mismatch",
    # A stored dynamic has no parameter values this release reads. API v1
    # stores no dynamic without values, so they are stored where this release
    # doesn't read them; the dynamic is not applied as current law.
    "dynamic_without_values",
]
EconomyRefusalCode = Literal[
    CallerRowRefusalCode, ServiceStateRefusalCode, RequestedVersionsRefusalCode
]
# Why stored values cannot be calculated (422).
EconomyUnprocessableCode = Literal[
    "missing_parameters",
    "overlapping_parameters",
    # A household report's stored household has no default year or cannot
    # be read, or the household functions' contract refuses what the report
    # would calculate: located at the household or a side's policy.
    "household_not_calculable",
    # The worker's .py release routes constituencies and local authorities to
    # no dataset of their own, so it has no local-area dataset for
    # ``data_source``: located at ``data_source``.
    "no_local_area_dataset",
    # A budget window's or household report's re-run asks for cliffs
    # (include_cliffs: true), which neither calculates; located at the field.
    "cliffs_not_available",
    # An economy or budget-window report's re-run lists variables to
    # calculate, which only a household report's runs do, or a household
    # report created without a run lists them, which no run records; located
    # at the field.
    "variables_not_available",
    # An extra calculation of a report run names a report that is not a
    # household report, whose runs calculate no household; located at the
    # path's report ID.
    "household_calculations_not_available",
]
# Why a stored record is not re-run now (409).
EconomyConflictCode = Literal[
    # The service does not re-run this kind of record, or the record lacks a
    # row it calculates on.
    "rerun_not_supported",
    # An extra calculation names a household report run on other versions
    # than the worker's: the report is re-run first.
    "report_run_not_current",
    # An extra calculation names a household report run that failed: the
    # report is re-run first.
    "report_run_failed",
]
# Why a route cannot answer now (503); retry after ``Retry-After`` seconds.
EconomyUnavailableCode = Literal[
    # The service has no database or v2 Modal environment configured.
    "not_configured",
    "manifest_unavailable",
    "database_unavailable",
    # Modal refused the run's call, or did not accept it in time; the record
    # named was created and its run failed at once.
    "modal_call_refused",
]
# Every code an economy route's error answer carries.
EconomyErrorCode = Literal[
    EconomyRefusalCode,
    EconomyUnprocessableCode,
    EconomyConflictCode,
    EconomyUnavailableCode,
    "internal_error",
    "unknown_report",
    "unknown_simulation",
    # An extra calculation names a run the report doesn't have.
    "unknown_report_run",
]


def omit_null_default(schema: dict[str, Any]) -> None:
    """Leave out a field's null default: the field is omitted rather than null."""
    schema.pop("default", None)


class _Request(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)


class PolicyChoice(_Request):
    """A simulation's stored policy and dynamic; neither means current law."""

    policy_id: UUID | None = None
    dynamic_id: UUID | None = None


class EconomySimulationRequest(PolicyChoice, VersionedRequest):
    """An economy simulation: a policy and dynamic applied to one region's data.

    ``region_code`` is a region of the country's catalog version for the
    worker's .py version (``us``, ``state/ca``, ``country/wales``);
    the simulation runs on the dataset that version gives the region.
    """

    country: CountryId
    simulation_type: Literal["economy"]
    year: SimulationYear
    region_code: CatalogKey


class EconomyReportRequest(VersionedRequest):
    """An economy report: a baseline and a reform simulation of one region's data.

    Both simulations use the report's year and region, and the region's
    dataset, as ``EconomySimulationRequest`` describes them.
    ``include_cliffs: true`` starts a cliff calculation for each side's
    simulation run that has none, and joins one being calculated: a run's
    cliffs are a calculation of their own, shared by every report naming
    the run. It is never stored and in no key, so a request with it ends on
    the same report and runs as one without. ``spm`` selects the SPM
    forecast scenario and geography; omit it, rather than sending null, to
    use the bundle's certified defaults.

    ``data_source: "local_area_dataset"`` runs the report on the bundle's
    local-area dataset, the one its .py release routes constituencies and
    local authorities to, in place of the region's own: the report returns
    its full results and its constituency and local-authority impacts, and
    its simulation runs' cliffs when asked. Only a UK report whose region is
    ``uk`` or one of the four ``country/*`` nations may ask; omit it, rather
    than sending null, to use the region's dataset. It is never stored as
    an option: the dataset it chooses is stored with the report's
    simulations.
    """

    country: CountryId
    report_type: Literal["economy"]
    label: ReportLabel | None = Field(default=None, description=LABEL_NOT_STORED)
    description: ReportDescription | None = Field(
        default=None, description=DESCRIPTION_NOT_STORED
    )
    year: SimulationYear
    region_code: CatalogKey
    baseline: PolicyChoice
    reform: PolicyChoice
    include_cliffs: StrictBool = False
    spm: SPMSelection | SkipJsonSchema[None] = Field(
        default=None, json_schema_extra=omit_null_default
    )
    # Last, so its check can read the country and region.
    data_source: LocalAreaDataSource | SkipJsonSchema[None] = Field(
        default=None, json_schema_extra=omit_null_default
    )

    @field_validator("spm", mode="before")
    @classmethod
    def refuse_null_spm(cls, value: object) -> object:
        """Refuse an explicit null; omit ``spm`` to send no settings."""
        if value is None:
            msg = "spm must be an object when given; omit it to send no settings"
            raise ValueError(msg)
        return value

    @field_validator("data_source", mode="before")
    @classmethod
    def refuse_another_data_source(cls, value: object) -> object:
        """Refuse null and any other value with one reason.

        Omit ``data_source`` to use the region's dataset. Without this,
        another value would be refused once by each member of the field's
        type.
        """
        if value != LOCAL_AREA_DATA_SOURCE:
            msg = (
                f'data_source must be "{LOCAL_AREA_DATA_SOURCE}" when given; omit '
                "it to use the region's dataset"
            )
            raise ValueError(msg)
        return value

    @field_validator("data_source")
    @classmethod
    def refuse_a_data_source_the_region_cannot_have(
        cls, data_source: LocalAreaDataSource | None, info: ValidationInfo
    ) -> LocalAreaDataSource | None:
        """Refuse the local-area dataset for another country or region.

        Only a UK report whose region is UK-wide or a nation may run on it. A
        country or region that failed its own validation is reported by that
        field alone.
        """
        country = info.data.get("country")
        region_code = info.data.get("region_code")
        if data_source is None or country is None or region_code is None:
            return data_source
        if country != "uk":
            msg = "the local-area dataset is available only to UK reports"
            raise ValueError(msg)
        if region_code not in LOCAL_AREA_DATA_SOURCE_REGIONS:
            accepted = ", ".join(sorted(LOCAL_AREA_DATA_SOURCE_REGIONS))
            msg = (
                "the local-area dataset needs a UK-wide or nation region "
                f"({accepted}), not {region_code!r}"
            )
            raise ValueError(msg)
        return data_source

    def options(self) -> dict[str, Any]:
        """Return the request's options, as its calculation reads them.

        ``spm`` holds only the settings the request gave, and is left out
        when it gave none. The report stores the selection alone
        (``economy_requests.stored_options``). Neither ``include_cliffs``
        nor ``data_source`` is an option: cliffs are each simulation run's
        own calculation, and the dataset ``data_source`` chooses is stored
        with the report's simulations.
        """
        if self.spm is None:
            return {}
        return {"spm": self.spm.model_dump(mode="json")}


class SimulationRerunRequest(VersionedRequest):
    """A stored economy simulation's re-run on the worker's versions."""


class ReportRerunRequest(VersionedRequest):
    """A stored report's re-run on the worker's versions.

    Without ``force``, a re-run of a report created by key (economy,
    budget window or household) joins the report's run on those versions
    that hasn't failed and wasn't forced, pending, running or succeeded,
    and otherwise each side joins its simulation's run on them or gets a
    new one, as a new report's side does. With it, and always for a report
    created before keys (C1 · 24's interim answer B), the report's
    simulations are calculated again, as an extra run marked forced that
    nothing joins.

    ``include_cliffs: true`` starts a cliff calculation for each simulation
    run the economy report's run names that has none, as a create's does,
    whether the re-run joined its run or created it. A report stored before
    C1 · 27 asking for cliffs asks for them on its re-run too. A budget
    window or household report calculates no cliffs, and its re-run asking
    for them is refused (422 ``cliffs_not_available``).

    ``variables`` lists the variables a household report's re-run calculates
    on each simulation run it creates, as a household report's create does;
    without it, every variable. A run the re-run joins keeps its own list.
    Only a household report's runs calculate household variables, so any
    other report's re-run listing them is refused (422
    ``variables_not_available``).
    """

    force: StrictBool = False
    include_cliffs: StrictBool = False
    variables: ReportVariables | None = None


class _Answer(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class EconomySimulationCreated(_Answer):
    """The simulation a request created or re-ran, its run and that run's status.

    For a run the request created, the status is the run's when its call's
    ID was recorded: ``pending``, or whatever the simulation function had
    made it by then if it claimed the run first. A run whose call Modal
    didn't confirm, or whose call's ID couldn't be recorded, is answered
    ``pending``. A re-run that joined a run answers that run's status as
    read.
    """

    simulation_id: UUID
    simulation_run_id: UUID
    status: SimulationStatus


class CliffCalculationState(_Answer):
    """A simulation run's cliff calculation a request started or joined.

    ``cliff_result_id`` is the calculation's row; ``status`` is ``pending``
    or ``running`` while it is calculated, ``succeeded`` once it holds the
    run's cliff gap and share, and ``failed`` once it failed (the next
    request asking for cliffs starts another). A calculation the request
    joined is answered with its status as read, never ``failed``. One it
    started is answered with its status when its call's ID was recorded:
    ``pending``, or what the worker had made it by then, ``failed``
    included; ``failed`` when Modal refused or didn't confirm the call and
    it was failed; and ``pending`` when that call's ID couldn't be recorded,
    or the worker claimed it after an unconfirmed call.
    """

    cliff_result_id: UUID
    status: SimulationStatus


class ReportCliffs(_Answer):
    """Each side's cliff calculation: of the simulation run that side names.

    One simulation run on both sides names one calculation on both.
    """

    baseline: CliffCalculationState
    reform: CliffCalculationState


class EconomyReportCreated(_Answer):
    """The report a request ended on, its run and that run's status.

    The report and run are the ones a create found or created by key, or a
    re-run joined or created. For a run the request created, the status is
    the run's when its call's ID was recorded: ``pending``, or whatever the
    coordinator had made it by then if it claimed the run first. A run whose
    call Modal didn't confirm, or whose call's ID couldn't be recorded, is
    answered ``pending``. A joined run answers its status as read. Each side
    names its simulation and simulation run; ``…_reused`` is true for a side
    whose run this request didn't create: another request's run, in any
    state, that the side joined, or, on a joined report run, that run's own.
    ``cliffs``, given only when the request asked for them, names each
    side's cliff calculation.
    """

    report_id: UUID
    report_run_id: UUID
    status: ReportRunStatus
    baseline_simulation_id: UUID
    baseline_simulation_run_id: UUID
    baseline_reused: bool
    reform_simulation_id: UUID
    reform_simulation_run_id: UUID
    reform_reused: bool
    # Left out of the answer when the request didn't ask for cliffs.
    cliffs: ReportCliffs | None = Field(
        default=None, exclude_if=lambda value: value is None
    )


class SimulationRunRead(_Answer):
    """A simulation run's state: its status, versions, error message and times."""

    run_id: UUID
    status: SimulationStatus
    country_package_version: str
    policyengine_version: str
    error_message: str | None
    created_at: datetime
    started_at: datetime | None
    completed_at: datetime | None


class ReportRunRead(_Answer):
    """A report run's state, and the simulation runs it compares."""

    run_id: UUID
    status: ReportRunStatus
    country_package_version: str
    policyengine_version: str
    error_message: str | None
    created_at: datetime
    started_at: datetime | None
    completed_at: datetime | None
    baseline_simulation_run_id: UUID
    reform_simulation_run_id: UUID | None


class EconomyReportState(_Answer):
    """A report, its two simulations and its newest run, as they stand.

    The newest run is the one created last, ties going to the larger ID;
    ``run`` is null for a report with none. Its results are read from the
    Public API.
    """

    report_id: UUID
    country: str
    baseline_simulation_id: UUID | None
    reform_simulation_id: UUID | None
    run: ReportRunRead | None


class EconomySimulationState(_Answer):
    """A simulation and its newest run, as they stand; ``run`` null with none."""

    simulation_id: UUID
    run: SimulationRunRead | None


class EconomyError(_Answer):
    """Why an economy route refused a request or cannot answer now.

    ``report_id`` (on ``/reports``) or ``simulation_id`` (on
    ``/simulations``) is set only with ``modal_call_refused``: it names the
    record the service created or re-ran, whose new run it failed because
    Modal refused the call or didn't accept it in time. ``run_id`` names
    that new run on a re-run (a budget window's: its budget-window run).
    """

    code: EconomyErrorCode
    detail: str
    report_id: UUID | None = None
    simulation_id: UUID | None = None
    run_id: UUID | None = None


class EconomyRequestReason(BaseModel):
    """One reason a request cannot be calculated, as FastAPI writes a field error.

    ``loc`` starts with the request field the reason traces to. FastAPI's own
    field errors may also carry ``input`` and ``ctx``.
    """

    model_config = ConfigDict(extra="allow", frozen=True)

    loc: list[str | int]
    msg: str
    type: str


class EconomyRequestUnprocessable(_Answer):
    """A request that cannot be calculated (422), one reason per refused field.

    Request fields FastAPI refuses carry no ``code``. Stored values that
    cannot be calculated carry one: ``missing_parameters`` for a policy or
    dynamic setting parameters the catalog version lacks, and
    ``overlapping_parameters`` for a policy and dynamic setting the same one.
    ``no_local_area_dataset`` refuses ``data_source`` on a .py release that
    routes constituencies and local authorities to no dataset of their own:
    its national reports calculate both area levels themselves.
    """

    detail: list[EconomyRequestReason]
    code: EconomyUnprocessableCode | SkipJsonSchema[None] = Field(
        default=None, json_schema_extra=omit_null_default
    )
