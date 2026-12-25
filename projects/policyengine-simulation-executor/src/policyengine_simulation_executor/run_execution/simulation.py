"""Execution of one API v2 simulation, on the run its call names."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from contextlib import nullcontext
from dataclasses import dataclass, replace
from functools import partial
from typing import TYPE_CHECKING, Any

import pandas as pd
from policyengine.core import Simulation
from policyengine_simulation_contract.run_contracts import (
    PlannedSimulationExecutionInput,
    RunCallContext,
    SimulationExecutionInput,
)
from policyengine_simulation_observability.stages import (
    V2_SIMULATION_STAGES,
    Stage,
    StagePlan,
)

from policyengine_simulation_executor.installed_bundle import load_installed_bundle
from policyengine_simulation_executor.prebuilt_cache import levels
from policyengine_simulation_executor.uk_local_authority_metadata import (
    detect_uk_area_dataset_metadata,
    detect_uk_run_dataset_metadata,
)

from .cached_simulation import CachedSimulation, qualifying_cache_identity
from .cliff_results import run_named_cliff_result
from .dataset_download_retry import load_with_download_retry
from .dependencies import artifact_store
from .failure_causes import (
    StageProgress,
    StageTracking,
    tracked_stage,
)
from .local_area_datasets import (
    local_area_dataset_name,
    named_local_area_dataset,
    run_dataset_selection,
)
from .output_planning import (
    apply_output_plan,
    current_law_equivalent,
    resolve_simulation_output_plan,
    validate_output_frames,
    with_zero_labor_supply_responses,
)
from .partition import should_segment_simulation
from .report_run_access import report_run_store
from .report_run_recording import SimulationRunRecorder
from .reused_outputs import CloudStorageOutputFiles
from .simulation_runs import run_simulation_run
from .uk_part_data import require_uk_part_data
from .worker_inputs import simulation_runtime_params

if TYPE_CHECKING:
    from contextlib import AbstractContextManager
    from types import ModuleType

    from policyengine.core import Dataset
    from policyengine_observability import ObservabilityRuntime
    from policyengine_simulation_contract.installed_bundle import CountryId
    from policyengine_simulation_contract.run_contracts import OutputPlan
    from policyengine_simulation_contract.spm import SPMProvenance
    from policyengine_simulation_contract.uk_geography import UKLocalAuthorityMetadata

    from policyengine_simulation_executor.run_files import (
        RunFileStore,
    )
    from policyengine_simulation_executor.simulation_runtime import (
        DatasetSelection,
        RegionResolution,
    )

    from .cliff_results import CliffResultWriter
    from .report_run_access import ReportRunWriter
    from .reused_outputs import OutputFileReader


@dataclass(frozen=True)
class SimulationCalculation:
    """A calculator's entity output frames plus metadata stored alongside them."""

    frames: Mapping[str, pd.DataFrame]
    calculation_provenance: SPMProvenance | None = None
    uk_local_authority_metadata: UKLocalAuthorityMetadata | None = None
    cache_outcome: str | None = None


@dataclass(frozen=True)
class ResolvedSimulationInputs:
    """The country model, region, dataset selection and dataset a run uses."""

    country_module: ModuleType
    region: RegionResolution
    dataset_selection: DatasetSelection
    dataset: Dataset


def build_cached_simulation(
    params: dict[str, Any],
    *,
    resolved: ResolvedSimulationInputs,
    policy: dict[str, Any] | None,
    execution: PlannedSimulationExecutionInput,
) -> Simulation:
    """Construct an API v2 simulation without selecting v1 cache code."""
    from policyengine_simulation_executor.spm import normalize_runtime_spm

    selection = normalize_runtime_spm(params)
    identity = qualifying_cache_identity(
        execution,
        resolved=load_installed_bundle(),
        run=levels.RunScope(
            country=execution.geography.country,
            year=execution.year,
            region=resolved.region,
            dataset=resolved.dataset_selection,
        ),
        spm=selection,
    )
    spm_kwargs: dict[str, Any] = {"spm": selection} if selection is not None else {}
    if identity is None:
        return Simulation(
            **spm_kwargs,
            dataset=resolved.dataset,
            tax_benefit_model_version=resolved.country_module.model,
            policy=policy,
            scoping_strategy=resolved.region.scoping_strategy,
        )
    model = CachedSimulation(
        **spm_kwargs,
        id=identity.simulation_id,
        dataset=resolved.dataset,
        tax_benefit_model_version=resolved.country_module.model,
        policy=policy,
        scoping_strategy=resolved.region.scoping_strategy,
    )
    model.configure_prebuilt_cache(execution.output_plan)
    return model


def _require_installed_bundle(simulation: SimulationExecutionInput) -> None:
    resolved = load_installed_bundle()
    if resolved.bundle_manifest_sha256 != simulation.bundle.bundle_manifest_sha256:
        msg = "installed bundle digest differs from the simulation input"
        raise RuntimeError(msg)
    if resolved.bundle.policyengine_version != simulation.bundle.policyengine_version:
        msg = "installed PolicyEngine.py version differs from the input"
        raise RuntimeError(msg)
    country = next(
        item
        for item in resolved.bundle.countries
        if item.country == simulation.geography.country
    )
    # A region loads the dataset the bundle names for its region type, and a
    # local-area run of the UK or a nation the local-area dataset. Entry
    # services released before regional provenance name the default dataset
    # for every region, so the default stays accepted until they are updated.
    regional = country.dataset_for_region(simulation.geography.region)
    named = simulation.bundle.dataset.identity
    regional_entry = named_local_area_dataset(country, simulation) or next(
        (item for item in country.datasets if item.identity == regional), None
    )
    if regional_entry is not None and named == regional_entry.identity:
        expected_dataset = {
            "dataset_identity": regional_entry.identity,
            "dataset_uri": regional_entry.uri,
            "dataset_revision": regional_entry.artifact_revision,
        }
    else:
        expected_dataset = {
            "dataset_identity": country.default_dataset,
            "dataset_uri": country.default_dataset_uri,
            "dataset_revision": country.data_artifact_revision,
        }
    expected = {
        "country_package_name": country.country_package_name,
        "country_package_version": country.country_package_version,
        **expected_dataset,
    }
    actual = {
        "country_package_name": simulation.bundle.country_package_name,
        "country_package_version": simulation.bundle.country_package_version,
        "dataset_identity": simulation.bundle.dataset.identity,
        "dataset_uri": simulation.bundle.dataset.uri,
        "dataset_revision": simulation.bundle.dataset.artifact_revision,
    }
    if actual != expected:
        msg = "simulation provenance differs from the installed bundle"
        raise RuntimeError(msg)


def _require_loaded_dataset_matches_provenance(
    simulation: SimulationExecutionInput, selection: DatasetSelection
) -> None:
    """Require a calculation to load the dataset its provenance names.

    The provenance is recorded with the simulation's output, so it must name the
    dataset the region actually loads. The one accepted difference is a
    state or district run whose provenance names the default dataset while it
    loads a regional one: entry services released before regional provenance
    send that until they are updated.
    """
    from policyengine_simulation_executor.simulation_runtime import (  # noqa: PLC0415  # resolved per call so tests can patch simulation_runtime helpers
        resolve_dataset_reference,
    )

    named = simulation.bundle.dataset
    if (selection.name, selection.uri) == (named.identity, named.uri):
        return
    if not selection.is_default and named.identity == resolve_dataset_reference(
        simulation.geography.country
    ):
        return
    msg = (
        "simulation provenance names a dataset other than the dataset its region loads"
    )
    raise RuntimeError(msg)


def _load_calculation_dataset(
    simulation: PlannedSimulationExecutionInput,
    params: dict[str, Any],
    *,
    region: RegionResolution,
    dataset_selection: DatasetSelection,
    country_module: ModuleType,
) -> Dataset:
    """Load a calculation's dataset, from its prebuilt year file when there is one.

    A US state or district without one reads the year file
    ``levels.run_dataset_folder`` prepares from the state's own source file.
    A part of a split UK-wide run is then checked for what its households
    need from the whole dataset, before they are filtered to its own
    (``require_uk_part_data``).
    """
    from policyengine_simulation_executor.simulation_runtime import (  # noqa: PLC0415  # resolved per call so tests can patch simulation_runtime helpers
        _load_dataset,
        resolve_data_folder,
    )

    # Read through the module, so tests can replace the lookup.
    prebuilt = levels.run_dataset_folder(
        levels.RunScope(
            country=simulation.geography.country,
            year=simulation.year,
            region=region,
            dataset=dataset_selection,
        ),
        resolve_data_folder(),
    )
    dataset = load_with_download_retry(
        partial(
            _load_dataset,
            params,
            selection=dataset_selection,
            country_module=country_module,
            data_folder=None if prebuilt is None else prebuilt.folder,
        ),
        dataset_name=dataset_selection.name,
    )
    require_uk_part_data(simulation, dataset, dataset_name=dataset_selection.name)
    return dataset


def calculate_simulation_frames(
    simulation: PlannedSimulationExecutionInput,
    *,
    runtime: ObservabilityRuntime | None = None,
    stage_plan: StagePlan = V2_SIMULATION_STAGES,
    progress: StageProgress | None = None,
) -> SimulationCalculation:
    """Run one policy and return the coordinator-planned entity output tables."""
    if progress is None:
        progress = StageProgress(role=simulation.role.value)
    stage_span = partial(
        tracked_stage,
        tracking=StageTracking(stage_plan, progress, runtime),
    )
    if simulation.population.kind != "dataset":
        msg = "API v2 society-wide worker requires a dataset population"
        raise ValueError(msg)
    if simulation.population.artifact.uri != simulation.bundle.dataset.uri:
        msg = "population artifact differs from bundle dataset provenance"
        raise ValueError(msg)
    _require_installed_bundle(simulation)
    local_area_dataset = local_area_dataset_name(simulation)
    country = simulation.geography.country
    params = simulation_runtime_params(simulation)
    from policyengine_simulation_executor.simulation_runtime import (  # noqa: PLC0415  # resolved per call so tests can patch simulation_runtime helpers
        _country_module,
        normalise_policy,
        resolve_region,
        setup_gcp_credentials,
    )

    with (
        stage_span(Stage.CREDENTIAL_SETUP),
        setup_gcp_credentials(),
    ):
        with stage_span(Stage.COUNTRY_MODULE_LOAD):
            country_module = _country_module(country)
        with stage_span(Stage.REGION_RESOLUTION):
            region = resolve_region(
                country_module=country_module,
                country=country,
                params=params,
            )
        with stage_span(Stage.DATASET_RESOLUTION):
            dataset_selection = run_dataset_selection(
                params, region=region, simulation=simulation
            )
        _require_loaded_dataset_matches_provenance(simulation, dataset_selection)
        with stage_span(Stage.DATASET_LOAD):
            dataset = _load_calculation_dataset(
                simulation,
                params,
                region=region,
                dataset_selection=dataset_selection,
                country_module=country_module,
            )
        uk_local_authority_metadata = (
            detect_uk_run_dataset_metadata(
                country,
                dataset,
                region_code=region.code,
                dataset_name=dataset_selection.name,
            )
            if local_area_dataset is None
            # It must carry every column the area outputs read.
            else detect_uk_area_dataset_metadata(
                dataset, dataset_name=dataset_selection.name
            )
        )
        with stage_span(Stage.POLICY_NORMALIZATION):
            policy = normalise_policy(simulation.policy)
        with stage_span(Stage.SIMULATION_BUILD):
            model = build_cached_simulation(
                params,
                resolved=ResolvedSimulationInputs(
                    country_module=country_module,
                    region=region,
                    dataset_selection=dataset_selection,
                    dataset=dataset,
                ),
                policy=policy,
                execution=simulation,
            )
        with stage_span(Stage.V2_CALCULATION):
            apply_output_plan(model, simulation.output_plan)
            with (
                stage_span(Stage.V2_CACHE_LOOKUP)
                if hasattr(model, "cache_outcome")
                else nullcontext()
            ):
                model.ensure()
        cache_outcome = getattr(model, "cache_outcome", None)
        if runtime is not None and cache_outcome is not None:
            runtime.set_context(cache_outcome=cache_outcome)
        output_data = getattr(getattr(model, "output_dataset", None), "data", None)
        entity_data = getattr(output_data, "entity_data", None)
        if not isinstance(entity_data, Mapping):
            msg = "simulation produced no entity output tables"
            raise TypeError(msg)
        frames = {entity: pd.DataFrame(frame) for entity, frame in entity_data.items()}
        validate_output_frames(frames, simulation.output_plan)
        selection = getattr(model, "spm_config", None)
        calculation_provenance = None
        if selection is not None:
            from policyengine_simulation_executor.spm import (
                simulation_spm_calculation_provenance,
            )

            calculation_provenance = simulation_spm_calculation_provenance(
                model,
                selection,
            )
        return SimulationCalculation(
            frames=frames,
            calculation_provenance=calculation_provenance,
            uk_local_authority_metadata=uk_local_authority_metadata,
            cache_outcome=cache_outcome,
        )


@dataclass(frozen=True)
class SimulationWorkerDependencies:
    """Seams the single-simulation worker uses; unset seams use the defaults.

    The defaults are the private artifact bucket, the standard
    country-package calculation, the deployed region-group segment runner,
    no telemetry runtime, and, for a call that names a simulation run, the
    run store, the output planning of a simulation on its own, and the Cloud
    Storage reader of a succeeded run's output file; for one naming a cliff
    result, the cliff result store.
    """

    artifacts: RunFileStore | None = None
    calculator: Callable[
        [PlannedSimulationExecutionInput],
        Mapping[str, pd.DataFrame] | SimulationCalculation,
    ] = calculate_simulation_frames
    segmented_calculator: (
        Callable[
            [PlannedSimulationExecutionInput, Callable[[], bool]],
            SimulationCalculation,
        ]
        | None
    ) = None
    runtime: ObservabilityRuntime | None = None
    report_runs: ReportRunWriter | None = None
    output_plan_resolver: Callable[[SimulationExecutionInput], OutputPlan] = (
        resolve_simulation_output_plan
    )
    output_files: OutputFileReader | None = None
    cliff_results: CliffResultWriter | None = None


def run_single_simulation(
    payload: object,
    context_payload: object,
    *,
    required_country: CountryId,
    dependencies: SimulationWorkerDependencies | None = None,
    modal_call_id: str | None = None,
) -> dict[str, Any]:
    """Calculate one simulation, store its output, and return its descriptor.

    A call's context names the simulation run it claims, and
    ``run_simulation_run`` records that run alone, under ``modal_call_id``,
    keeping the output file in the simulation output bucket; one naming a
    cliff result calculates that run's cliffs (``cliff_results``). Any other
    call raises ``ValueError`` before anything is read or written.
    """
    dependencies = dependencies or SimulationWorkerDependencies()
    context = RunCallContext.model_validate(context_payload)
    if context.cliff_result_id is not None:
        return run_named_cliff_result(
            payload,
            context,
            required_country=required_country,
            dependencies=dependencies,
            calculate=_calculate,
            modal_call_id=modal_call_id,
        )
    if not context.records_runs:
        msg = "a worker's call names its simulation run or its cliff result"
        raise ValueError(msg)
    return _run_named_simulation_run(
        payload,
        context,
        required_country=required_country,
        dependencies=dependencies,
        modal_call_id=modal_call_id,
    )


def _run_named_simulation_run(
    payload: object,
    context: RunCallContext,
    *,
    required_country: CountryId,
    dependencies: SimulationWorkerDependencies,
    modal_call_id: str | None,
) -> dict[str, Any]:
    """Run a detailed-save call on the simulation run its context names.

    Raises ValueError, before any write, for a context naming a report run
    instead, or a call without its Modal call ID. The run store and the
    buckets are opened before the claim, so a missing setting claims
    nothing.
    """
    simulation_run_id = context.simulation_run_id
    if simulation_run_id is None:
        msg = "a worker's call names its simulation run, not a report run"
        raise ValueError(msg)
    if modal_call_id is None:
        msg = "a detailed-save worker needs its Modal call ID"
        raise ValueError(msg)
    runtime = dependencies.runtime
    recorder = SimulationRunRecorder(
        writer=dependencies.report_runs or report_run_store(runtime),
        simulation_run_id=simulation_run_id,
        modal_call_id=modal_call_id,
    )
    return run_simulation_run(
        payload,
        context,
        required_country=required_country,
        recorder=recorder,
        artifact_storage=dependencies.artifacts or artifact_store(),
        planner=dependencies.output_plan_resolver,
        calculate=partial(_calculate_run, dependencies=dependencies),
        output_files=dependencies.output_files or CloudStorageOutputFiles(),
        runtime=runtime,
    )


def _calculate_run(
    simulation: PlannedSimulationExecutionInput,
    dependencies: SimulationWorkerDependencies,
    *,
    progress: StageProgress,
    stage_span: Callable[[Stage], AbstractContextManager[object]],
    cancellation_requested: Callable[[], bool],
) -> SimulationCalculation:
    """Calculate a simulation run, from current law when it has the same figures.

    A baseline that only sets labour-supply parameters is calculated as
    current law (``current_law_equivalent``), and the responses its own plan
    stores are added as zeros, so its file holds the same columns either way.
    """
    calculate = partial(
        _calculate,
        dependencies=dependencies,
        progress=progress,
        stage_span=stage_span,
        cancellation_requested=cancellation_requested,
    )
    current_law = current_law_equivalent(simulation, dependencies.output_plan_resolver)
    if current_law is None:
        return calculate(simulation)
    calculated = calculate(current_law)
    return replace(
        calculated,
        frames=with_zero_labor_supply_responses(
            calculated.frames, simulation.output_plan, current_law.output_plan
        ),
    )


def _calculate(
    simulation: PlannedSimulationExecutionInput,
    dependencies: SimulationWorkerDependencies,
    *,
    progress: StageProgress,
    stage_span: Callable[[Stage], AbstractContextManager[object]],
    cancellation_requested: Callable[[], bool],
) -> SimulationCalculation:
    """Run the segmented, standard or injected calculation this simulation uses."""
    segmented_calculator = dependencies.segmented_calculator
    if segmented_calculator is not None and should_segment_simulation(simulation):
        calculated = segmented_calculator(simulation, cancellation_requested)
    elif dependencies.calculator is calculate_simulation_frames:
        calculated = calculate_simulation_frames(
            simulation,
            runtime=dependencies.runtime,
            progress=progress,
        )
    else:
        with stage_span(Stage.V2_CALCULATION):
            calculated = dependencies.calculator(simulation)
    if isinstance(calculated, SimulationCalculation):
        return calculated
    return SimulationCalculation(frames=calculated)
