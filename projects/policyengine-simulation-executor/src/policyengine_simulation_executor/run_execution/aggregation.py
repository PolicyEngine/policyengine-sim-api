"""Aggregation of completed baseline and reform simulation outputs."""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

import numpy as np
import pandas as pd
from policyengine.core import Simulation
from policyengine_simulation_contract.installed_bundle import region_type_of
from policyengine_simulation_contract.run_contracts import (
    OutputPlan,
    ReportExecutionInput,
    SimulationArtifactDescriptor,
    compute_output_plan_sha256,
)
from policyengine_simulation_contract.spm import build_spm_comparison_provenance

from policyengine_simulation_executor.uk_local_authority_metadata import (
    UK_AREA_REGION_TYPES,
    uk_area_breakdowns_omitted,
)

from .local_area_datasets import is_local_area_report

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    import pandas as pd
    from policyengine.tax_benefit_models.uk.datasets import PolicyEngineUKDataset
    from policyengine.tax_benefit_models.us.datasets import PolicyEngineUSDataset
    from policyengine_simulation_contract.installed_bundle import CountryId
    from policyengine_simulation_contract.run_contracts import DatasetProvenance
    from policyengine_simulation_contract.uk_geography import UKLocalAuthorityMetadata
    from pydantic import JsonValue


def reported_data_version(
    country: CountryId, dataset: DatasetProvenance, *, region: str
) -> str:
    """Return the ``data_version`` API v1's calculation reports for a report.

    ``dataset`` is the dataset the report's simulations are on, and ``region``
    the report's region code. API v1's calculation (``simulation_runtime``)
    labels a run with the loaded dataset's revision only for a US state or
    district run and for a UK local-area breakdown run; every other run gets
    the installed release's data version. So this returns the release's data
    version for a report on the country's default dataset, and for a UK
    constituency or local-authority report whichever dataset it is on (the
    local-area dataset, on a release that routes area regions to one). Every
    other report gets its dataset's revision: a US state or district report
    on the regional dataset, and a UK-wide or nation report on the local-area
    dataset (``is_local_area_report``), which stands for API v1's local-area
    breakdown run. Until policyengine.py 6.20.0 the default dataset's revision
    was the release's data version. Since then the US one is a Hugging Face
    commit, and since 6.20.1 the UK national and local-area ones are too, while
    each release keeps its version name.
    """
    from policyengine_simulation_executor.release_bundle import (  # noqa: PLC0415  # resolved per call so tests can patch release_bundle.get_country_release_bundle
        get_country_release_bundle,
    )

    release = get_country_release_bundle(country)
    if dataset.identity == release.default_dataset or _is_uk_area_region(
        country, region
    ):
        return release.data_version
    return dataset.artifact_revision


def _is_uk_area_region(country: CountryId, region: str) -> bool:
    """Whether ``region`` is a single UK constituency or local authority."""
    return country == "uk" and region_type_of(country, region) in UK_AREA_REGION_TYPES


def validate_uk_local_authority_metadata(
    country: CountryId,
    baseline: UKLocalAuthorityMetadata | None,
    reform: UKLocalAuthorityMetadata | None,
    *,
    region_code: str | None = None,
) -> UKLocalAuthorityMetadata | None:
    """Require matching UK authority metadata and reject it elsewhere.

    Retained artifacts are read without rerunning dataset detection, so a UK
    pair without metadata passes only with the same evidence detection needs:
    the report's region is national or nation-level and the bundle routes
    both constituency and local-authority regions to another dataset.
    """
    if country == "uk":
        if baseline is None and reform is None:
            from policyengine_simulation_executor.uk_local_authority_metadata import (  # noqa: PLC0415  # UK-only branch, reached only when a UK report has no metadata
                uk_area_codes_required,
            )

            if region_code is None or uk_area_codes_required(region_code):
                msg = "UK simulation artifact metadata is missing"
                raise ValueError(msg)
            return None
        if baseline is None or reform is None:
            msg = "UK simulation artifact metadata is missing on one side"
            raise ValueError(msg)
        if baseline != reform:
            msg = "UK simulation artifact boundary versions do not match"
            raise ValueError(msg)
        return baseline
    if baseline is not None or reform is not None:
        msg = "non-UK simulation artifacts contain UK authority metadata"
        raise ValueError(msg)
    return None


class PrecomputedSimulation(Simulation):
    """An API v2 aggregate input whose output dataset is already complete."""

    def ensure(self) -> None:
        """Do not recalculate frames loaded from API v2 artifacts."""
        return


def validate_aligned_outputs(
    report: ReportExecutionInput,
    baseline: SimulationArtifactDescriptor,
    reform: SimulationArtifactDescriptor,
    *,
    baseline_plan: OutputPlan,
    reform_plan: OutputPlan,
) -> None:
    """Check that two simulation artifacts can be aggregated as this report's pair.

    Raises ``ValueError`` unless the roles, evaluation, bundle, output schema
    and row identities line up, and each artifact names the plan its own
    simulation was given: its simulation's stored plan.
    """
    if baseline.role.value != "baseline" or reform.role.value != "reform":
        msg = "simulation artifacts have incorrect report roles"
        raise ValueError(msg)
    if (
        baseline.evaluation_id != report.evaluation_id
        or reform.evaluation_id != report.evaluation_id
    ):
        msg = "simulation artifacts name another report"
        raise ValueError(msg)
    if baseline.bundle != reform.bundle or baseline.bundle != report.baseline.bundle:
        msg = "simulation artifacts have incompatible bundle provenance"
        raise ValueError(msg)
    if baseline.output_schema_version != reform.output_schema_version:
        msg = "simulation artifacts use incompatible output schemas"
        raise ValueError(msg)
    if baseline.output_plan_sha256 != compute_output_plan_sha256(
        baseline_plan
    ) or reform.output_plan_sha256 != compute_output_plan_sha256(reform_plan):
        msg = "simulation artifacts do not satisfy the report output plan"
        raise ValueError(msg)
    if baseline.row_identity != reform.row_identity:
        msg = "simulation artifacts have incompatible stable row identities"
        raise ValueError(msg)


def _dataset_from_frames(
    frames: Mapping[str, pd.DataFrame],
    *,
    country: CountryId,
    year: int,
) -> PolicyEngineUSDataset | PolicyEngineUKDataset:
    from microdf import (  # noqa: PLC0415  # dataset rebuild: kept with the country dataset classes below, which load lazily
        MicroDataFrame,
    )

    fields = {}
    for entity, frame in frames.items():
        weight_column = f"{entity}_weight"
        fields[entity] = (
            MicroDataFrame(frame, weights=weight_column)
            if weight_column in frame.columns
            else MicroDataFrame(frame)
        )
    if country == "us":
        from policyengine.tax_benefit_models.us.datasets import (
            PolicyEngineUSDataset,
            USYearData,
        )

        return PolicyEngineUSDataset(
            data=USYearData(**fields),
            year=year,
            filepath=None,
            name="simulation-output",
            description="Retained API v2 output",
        )
    from policyengine.tax_benefit_models.uk.datasets import (
        PolicyEngineUKDataset,
        UKYearData,
    )

    return PolicyEngineUKDataset(
        data=UKYearData(**fields),
        year=year,
        filepath=None,
        name="simulation-output",
        description="Retained API v2 output",
    )


def _with_income_deciles_ranked_over_all_households(
    frames: Mapping[str, pd.DataFrame],
) -> Mapping[str, pd.DataFrame]:
    """Return one side's tables with income tenths ranked over all their households.

    The country model ranks only the households it calculates, so a side
    calculated in region groups stores tenths ranked inside each group. This is
    the model's own rule for ``household_income_decile``, applied to every
    household of the side: the person-weighted tenth of its net income, and -1
    when that income is negative. ``frames`` itself is returned when it stores
    no tenths.
    """
    from microdf import (  # noqa: PLC0415  # loaded lazily, as _dataset_from_frames loads it
        MicroSeries,
    )

    household = frames["household"]
    if "household_income_decile" not in household.columns:
        return frames
    income = MicroSeries(
        household["household_net_income"],
        weights=household["household_weight"] * household["household_count_people"],
    )
    deciles = income.decile_rank().mask(income < 0, -1)
    return {
        **frames,
        "household": household.assign(
            household_income_decile=deciles.astype(
                household["household_income_decile"].dtype
            )
        ),
    }


# The household columns each part of a UK-wide side stores beyond the UK plan
# (``output_planning.SEGMENT_PART_COLUMNS``): a side whose stored household
# table holds both was calculated in parts.
_UK_PART_HOUSEHOLD_COLUMNS = ("equiv_hbai_household_net_income_ahc", "total_wealth")

# policyengine-uk's relative poverty line: 60% of the person-weighted median.
_UK_RELATIVE_POVERTY_LINE_SHARE = 0.6


def _with_uk_population_columns_recalculated(
    frames: Mapping[str, pd.DataFrame],
) -> Mapping[str, pd.DataFrame]:
    """Return one UK side's tables with its population-wide columns calculated again.

    policyengine-uk calculates four household columns over the households it
    is given (with the same formulas in 3.0.1 and 3.12.3), so a side
    calculated in parts stores each part's own. This applies the model's
    formulas to every household of the side, in file order (ascending
    ``household_id``), on the stored values the formulas read, so a whole
    side's tables get back the values they store:

    - ``household_income_decile``: the person-weighted tenth of
      ``equiv_hbai_household_net_income``, equal incomes sharing a rank;
    - ``household_wealth_decile``: the person-weighted tenth of each
      household's place in the stable order of ``total_wealth`` (equal
      wealth ranked in file order), and -1 when wealth is negative;
    - ``in_relative_poverty_bhc`` and ``in_relative_poverty_ahc``: income
      before, or after, housing costs below 60% of its person-weighted
      median.

    ``frames`` itself is returned when the household table lacks either part
    column (a side calculated whole, whose stored values are the model's
    own), or stores none of the four.
    """
    from microdf import (  # noqa: PLC0415  # loaded lazily, as _dataset_from_frames loads it
        MicroSeries,
    )

    household = frames["household"]
    if not set(_UK_PART_HOUSEHOLD_COLUMNS) <= set(household.columns):
        return frames
    file_order = np.argsort(household["household_id"].to_numpy(), kind="stable")
    in_file_order = household.iloc[file_order]

    def column_values(name: str) -> np.ndarray:
        return in_file_order[name].to_numpy()

    person_weight = column_values("household_weight") * column_values(
        "household_count_people"
    )
    recalculated: dict[str, np.ndarray] = {}
    if "household_income_decile" in household.columns:
        income = MicroSeries(
            column_values("equiv_hbai_household_net_income"), weights=person_weight
        )
        recalculated["household_income_decile"] = np.asarray(income.decile_rank())
    if "household_wealth_decile" in household.columns:
        wealth = column_values("total_wealth")
        wealth_rank = np.empty(len(wealth), dtype=int)
        wealth_rank[np.argsort(wealth, kind="stable")] = np.arange(len(wealth))
        wealth_decile = np.asarray(
            MicroSeries(wealth_rank, weights=person_weight).decile_rank()
        )
        recalculated["household_wealth_decile"] = np.where(
            wealth < 0, -1, wealth_decile
        )
    for flag, income_column in (
        ("in_relative_poverty_bhc", "equiv_hbai_household_net_income"),
        ("in_relative_poverty_ahc", "equiv_hbai_household_net_income_ahc"),
    ):
        if flag in household.columns:
            income_values = column_values(income_column)
            median_income = MicroSeries(income_values, weights=person_weight).median()
            recalculated[flag] = income_values < (
                median_income * _UK_RELATIVE_POVERTY_LINE_SHARE
            )
    if not recalculated:
        return frames
    in_table_order = {}
    for column, values in recalculated.items():
        # Each value back at its household's row, by position.
        placed = np.empty(len(values), dtype=values.dtype)
        placed[file_order] = values
        in_table_order[column] = placed
    stored_dtypes = {column: household[column].dtype for column in in_table_order}
    return {
        **frames,
        "household": household.assign(**in_table_order).astype(stored_dtypes),
    }


# The columns a country's model calculates over the whole population, which a
# national side calculated in parts holds for each part only, so a national
# report calculates them again over all its households, by country.
POPULATION_COLUMN_RECALCULATIONS: Mapping[
    str,
    Callable[[Mapping[str, pd.DataFrame]], Mapping[str, pd.DataFrame]],
] = MappingProxyType(
    {
        "us": _with_income_deciles_ranked_over_all_households,
        "uk": _with_uk_population_columns_recalculated,
    }
)


def _with_population_columns_recalculated(
    country: str, frames: Mapping[str, pd.DataFrame]
) -> Mapping[str, pd.DataFrame]:
    """Return one national side's tables with its country's population columns redone.

    ``frames`` itself when ``country`` has no entry in
    ``POPULATION_COLUMN_RECALCULATIONS``.
    """
    recalculate = POPULATION_COLUMN_RECALCULATIONS.get(country)
    if recalculate is None:
        return frames
    return recalculate(frames)


@dataclass(frozen=True)
class RetainedSimulationOutput:
    """One role's retained output frames and the artifact descriptor they came from."""

    frames: Mapping[str, pd.DataFrame]
    descriptor: SimulationArtifactDescriptor


def build_aggregate_report(
    *,
    report: ReportExecutionInput,
    baseline: RetainedSimulationOutput,
    reform: RetainedSimulationOutput,
    uk_local_authority_metadata: UKLocalAuthorityMetadata | None = None,
) -> dict[str, Any]:
    """Build the aggregate report payload from retained baseline and reform frames.

    Runs the standard macro output builder over stand-in simulations that load
    the stored frames, so no model is recomputed. A UK national or nation-level
    report whose bundle routes area regions to another dataset has no area
    codes in its frames (see ``output_planning``), so its constituency and
    local-authority breakdowns are left out, unless the report is on that
    dataset (``is_local_area_report``): it then gets both levels and their
    withheld codes, from the same disclosure pass, and raises ``ValueError``
    when a level has neither published nor withheld areas, so a succeeded run
    always has rows for each level. A national report calculates both sides'
    population-wide columns again over all their households, for a country
    with an entry in ``POPULATION_COLUMN_RECALCULATIONS`` (the US ranks its
    income tenths again), since a side calculated in region groups holds them
    calculated inside each group.
    """
    from policyengine_simulation_executor.simulation_output_builder import (  # noqa: PLC0415  # resolved per call so tests can patch simulation_output_builder.SimulationOutputBuilder
        SimulationOutputBuilder,
    )
    from policyengine_simulation_executor.simulation_runtime import (  # noqa: PLC0415  # resolved per call so tests can patch simulation_runtime._country_module
        _country_module,
        wrapper_policy,
    )

    country = report.baseline.geography.country
    country_module = _country_module(country)
    baseline_frames, reform_frames = baseline.frames, reform.frames
    if region_type_of(country, report.baseline.geography.region) == "national":
        baseline_frames = _with_population_columns_recalculated(
            country, baseline_frames
        )
        reform_frames = _with_population_columns_recalculated(country, reform_frames)
    datasets = {
        "baseline": _dataset_from_frames(
            baseline_frames,
            country=country,
            year=report.baseline.year,
        ),
        "reform": _dataset_from_frames(
            reform_frames,
            country=country,
            year=report.reform.year,
        ),
    }

    def stand_in(
        dataset: PolicyEngineUSDataset | PolicyEngineUKDataset,
        policy: dict[str, JsonValue],
    ) -> PrecomputedSimulation:
        simulation = PrecomputedSimulation(
            dataset=dataset,
            tax_benefit_model_version=country_module.model,
            # Interval keys need compiling: the wrapper's dict compiler
            # rejects them.
            policy=wrapper_policy(
                policy, country_module=country_module, year=dataset.year
            ),
        )
        simulation.output_dataset = dataset
        return simulation

    params = {
        "country": country,
        "scope": "macro",
        "data": report.baseline.bundle.dataset.uri,
        "data_version": report.baseline.bundle.dataset.artifact_revision,
        "time_period": str(report.baseline.year),
        "region": report.baseline.geography.region,
        **report.baseline.options,
    }
    local_area_report = is_local_area_report(report)
    builder = SimulationOutputBuilder(
        country=country,
        simulation_params=params,
        country_module=country_module,
        dataset=datasets["baseline"],
        baseline=stand_in(datasets["baseline"], report.baseline.policy),
        reform=stand_in(datasets["reform"], report.reform.policy),
        resolved_data_version=reported_data_version(
            country,
            report.baseline.bundle.dataset,
            region=report.baseline.geography.region,
        ),
        resolved_region_code=report.baseline.geography.region,
        uk_local_authority_metadata=uk_local_authority_metadata,
        omit_uk_area_breakdowns=not local_area_report
        and uk_area_breakdowns_omitted(country, report.baseline.geography.region),
    )
    output = builder.serialize()
    withheld = builder.uk_withheld_area_codes() if local_area_report else None
    if withheld is not None:
        _require_estimated_areas(output, withheld)
        output["constituency_withheld_codes"] = withheld["constituency"]
        output["local_authority_withheld_codes"] = withheld["local_authority"]
    output.update(
        build_spm_result(
            report=report,
            baseline_descriptor=baseline.descriptor,
            reform_descriptor=reform.descriptor,
        )
    )
    return {
        "contract_version": 1,
        "aggregate_schema_version": 1,
        "evaluation_id": str(report.evaluation_id),
        "requested_aggregates": [item.value for item in report.requested_aggregates],
        "bundle": report.baseline.bundle.model_dump(mode="json"),
        "result": output,
    }


def _require_estimated_areas(
    output: Mapping[str, Any], withheld: Mapping[str, list[str]]
) -> None:
    """Raise unless each UK area level has an area, published or withheld.

    Disclosure control may withhold every area of a level, but a UK-wide or
    nation report on the local-area dataset always estimates some, so a level
    with neither means its area results weren't calculated. A succeeded run
    of such a report then always has rows for each level.
    """
    for level in ("constituency", "local_authority"):
        if not (output.get(f"{level}_impact") or withheld[level]):
            msg = f"the local-area report estimated no {level} area"
            raise ValueError(msg)


def build_spm_result(
    *,
    report: ReportExecutionInput,
    baseline_descriptor: SimulationArtifactDescriptor,
    reform_descriptor: SimulationArtifactDescriptor,
) -> dict[str, Any]:
    """Return the ``spm_provenance`` fields for the report; empty without SPM.

    Raises ``ValueError`` when either artifact lacks an SPM receipt covering the
    report year.
    """
    requested_spm = report.baseline.options.get("spm")
    if requested_spm is None:
        return {}

    baseline_provenance = baseline_descriptor.calculation_provenance
    reform_provenance = reform_descriptor.calculation_provenance
    if baseline_provenance is None or reform_provenance is None:
        msg = "SPM calculation provenance is missing"
        raise ValueError(msg)
    for receipt in (baseline_provenance, reform_provenance):
        if str(report.baseline.year) not in receipt.years:
            msg = "SPM calculation provenance does not cover report year"
            raise ValueError(msg)
    comparison = build_spm_comparison_provenance(
        baseline_receipts=[baseline_provenance],
        reform_receipts=[reform_provenance],
    )
    return {
        "spm_provenance": comparison.model_dump(mode="json", by_alias=True),
    }
