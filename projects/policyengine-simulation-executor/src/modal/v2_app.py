# pyright: reportAttributeAccessIssue=false
"""Separately named v2 Modal application: report coordinator and country workers.

A simulation worker's call calculates a simulation run, or, when its context
names a cliff result, that run's cliff gap and share. The simulation workers
are methods of Modal classes (``SimulationWorkerUS``, ``SimulationWorkerUK``
and ``SimulationSegmentWorkerUS``), whose containers restore from a memory
snapshot with their country's models loaded; their callers find each class
in ``policyengine_simulation_contract.simulation_worker_classes``. Besides
the API v2 report coordinator and simulation workers, it defines a
household calculation for each country, ``calculate_household_us`` and
``calculate_household_uk``, in an image without datasets: a method of a
Modal class (``HouseholdWorkerUS``, ``HouseholdWorkerUK``) whose containers
restore from a memory snapshot with the country's household model loaded.
The app defines no plain function of these names; callers find each class in
``policyengine_simulation_contract.household_execution``. A call calculates
one household under one policy, and records it on
the household job it names; or it calculates a household report run's
baseline and, if it has one, its reform, and records them on the report run
and its simulation runs. Both record with the Modal worker role's database
secret, the household calculations' only secret. A call that names neither,
as deployment validation makes, records nothing. A call may also name an
extra calculation of a household run; ``src/modal/v2_household_calls.py``
runs each household call.

This module defines additional resources. It does not rename or modify the
existing ``policyengine-simulation-py{version}`` applications.
"""

from __future__ import annotations

import os
import random
import time
from functools import partial
from typing import TYPE_CHECKING, Any, ClassVar

from policyengine_simulation_contract.worker_manifest import v2_application_name
from policyengine_simulation_executor import run_execution
from policyengine_simulation_executor.prebuilt_cache.store import (
    cache_manifest_digest_env_name,
)
from policyengine_simulation_executor.run_execution import report_run_access
from policyengine_simulation_executor.run_execution.report_run_access import (
    MODAL_WORKER_DATABASE_SECRET_NAME,
    MODAL_WORKER_DATABASE_URL_ENV,
)
from policyengine_simulation_executor.worker_timeouts import (
    COORDINATOR_TIMEOUT_SECONDS,
)
from policyengine_simulation_observability.observability import (
    init_process_observability,
)
from policyengine_simulation_observability.stages import (
    V2_CANONICAL_REPORT_STAGES,
    V2_SEGMENT_STAGES,
    V2_SIMULATION_STAGES,
    Stage,
)
from policyengine_simulation_observability.telemetry import (
    normalize_observability_context,
)
from src.modal.container_calls import ContainerCalls
from src.modal.container_observability import ContainerObservability
from src.modal.country_model_preload import preload_country_models
from src.modal.interrupted_inputs import stop_fetching_inputs_after_interruption
from src.modal.v2_household_calls import run_household_call
from src.modal.v2_household_scaling import household_function_scaling
from src.modal.v2_household_snapshot import load_household_model_before_snapshot
from src.modal.v2_images import (
    BUNDLE_VALUES,
    RESOLVED_BUNDLE,
    US_CACHE_BUCKET,
    US_CACHE_CONTENTS,
    US_CACHE_MANIFEST,
    V2_DATA_DIR,
    build_household_image,
    build_v2_image,
    coordinator_image,
    gcp_secret,
    hf_secret,
    household_image,
    uk_worker_image,
    us_worker_image,
)
from src.modal.v2_snapshot_warm_up import warm_up_first_calculation
from src.modal.v2_worker_resources import (
    HOUSEHOLD_WORKER_RESOURCES,
    SEGMENT_WORKER_RESOURCES,
    UK_SEGMENT_WORKER_RESOURCES,
    UK_SIMULATION_WORKER_RESOURCES,
    US_SIMULATION_WORKER_RESOURCES,
)

import modal

if TYPE_CHECKING:
    from collections.abc import Callable

    from policyengine_observability import ObservabilityRuntime
    from policyengine_simulation_contract.installed_bundle import CountryId
    from policyengine_simulation_contract.run_contracts import (
        PlannedSimulationExecutionInput,
    )
    from policyengine_simulation_executor.run_execution.simulation import (
        SimulationCalculation,
    )

# The images and the deploy-time values their build steps read live in
# src/modal/v2_images.py; this module keeps their names for the smoke apps and
# other code that imports them from here.
__all__ = [
    "BUNDLE_VALUES",
    "RESOLVED_BUNDLE",
    "US_CACHE_BUCKET",
    "US_CACHE_CONTENTS",
    "US_CACHE_MANIFEST",
    "V2_DATA_DIR",
    "build_household_image",
    "build_v2_image",
    "coordinator_image",
    "gcp_secret",
    "hf_secret",
    "household_image",
    "uk_worker_image",
    "us_worker_image",
]

APP_NAME = v2_application_name(RESOLVED_BUNDLE.bundle.policyengine_version)


if os.environ.get("MODAL_APP_NAME") not in {None, "", APP_NAME}:
    msg = "MODAL_APP_NAME does not match the bundle-derived v2 name"
    raise RuntimeError(msg)


app = modal.App(APP_NAME)
worker_buckets_secret = modal.Secret.from_name("policyengine-v2-worker-buckets")
worker_secrets = [
    gcp_secret,
    hf_secret,
    worker_buckets_secret,
]
# Only the functions that record a report run's, simulation run's, cliff
# result's or household job's status and results hold the Modal worker role's
# database credentials.
modal_worker_database_secret = modal.Secret.from_name(
    MODAL_WORKER_DATABASE_SECRET_NAME,
    required_keys=[MODAL_WORKER_DATABASE_URL_ENV],
)
report_run_writer_secrets = [*worker_secrets, modal_worker_database_secret]
_CONTAINER_CALLS = ContainerCalls()
# How long a deployment's describe_container_start call holds its worker
# container before it answers.
CONTAINER_START_HOLD_SECONDS = 300


def _validate(country: CountryId) -> dict:
    from policyengine_simulation_executor.worker_validation import (  # noqa: PLC0415  # Modal function body: loaded in the worker container, not at deploy time
        validate_country_worker,
    )

    return validate_country_worker(
        country=country,
        expected_bundle_manifest_sha256=os.environ["INSTALLED_BUNDLE_SHA256"],
        # Each worker image names its own country's cache manifest digest.
        expected_cache_manifest_sha256=os.environ.get(
            cache_manifest_digest_env_name(country)
        ),
    )


@app.function(
    image=us_worker_image,
    cpu=2.0,
    memory=4096,
    timeout=900,
    retries=0,
    secrets=worker_secrets,
)
def validate_worker_us() -> dict:
    """Validate the US worker image without serving and return its bundle values."""
    return _validate("us")


@app.function(
    image=uk_worker_image,
    cpu=2.0,
    # The cache check loads the national and the dense 2026 UK-wide baselines,
    # then the first part's baseline on each dataset the UK is split on.
    memory=16384,
    timeout=900,
    retries=0,
    secrets=worker_secrets,
)
def validate_worker_uk() -> dict:
    """Validate the UK worker image without serving and return its bundle values."""
    return _validate("uk")


# Each simulation worker is a method of a Modal class whose containers restore
# from a memory snapshot with the country's models loaded. Their CPU, memory,
# time and container limits are in src/modal/v2_worker_resources.py.
_SEGMENT_WORKER_OPTIONS: dict[str, Any] = {
    **SEGMENT_WORKER_RESOURCES,
    "image": us_worker_image,
    "secrets": worker_secrets,
}
_UK_SEGMENT_WORKER_OPTIONS: dict[str, Any] = {
    **UK_SEGMENT_WORKER_RESOURCES,
    "image": uk_worker_image,
    "secrets": worker_secrets,
}
_US_SIMULATION_WORKER_OPTIONS: dict[str, Any] = {
    **US_SIMULATION_WORKER_RESOURCES,
    "image": us_worker_image,
    "secrets": report_run_writer_secrets,
}
_UK_SIMULATION_WORKER_OPTIONS: dict[str, Any] = {
    **UK_SIMULATION_WORKER_RESOURCES,
    "image": uk_worker_image,
    "secrets": report_run_writer_secrets,
}


@stop_fetching_inputs_after_interruption(modal.experimental.stop_fetching_inputs)
def _run_single_simulation_segment(
    country: str,
    payload: dict,
    *,
    observability_context: dict | None = None,
    simulation_run_id: str | None = None,
) -> dict:
    """Calculate one region-group segment of a ``country`` simulation; return it.

    It logs under ``policyengine-v2-economy-<country>-segment-worker``.
    ``simulation_run_id`` names the detailed-save simulation run the segment
    calculates part of, for its telemetry only.
    """
    runtime = init_process_observability(
        service_name=f"policyengine-v2-economy-{country}-segment-worker",
        service_role="v2_economy_segment_worker",
        platform="modal",
        environment=os.getenv("MODAL_ENVIRONMENT", "local"),
        service_version=RESOLVED_BUNDLE.bundle.policyengine_version,
    )

    try:
        propagated = normalize_observability_context(observability_context)
        with runtime.operation(
            V2_SEGMENT_STAGES.name(Stage.V2_SEGMENT_EXECUTION),
            attributes={
                "runner_name": "v2",
                "modal_app_name": APP_NAME,
                "simulation_role": payload.get("simulation", {}).get("role"),
                "segment_index": payload.get("segment_index"),
                **run_execution.operation_record_attributes(
                    "simulation_runs",
                    run_execution.row_id_or_none(simulation_run_id),
                    modal.current_function_call_id(),
                ),
            },
            remote_context=propagated,
        ):
            _CONTAINER_CALLS.set_call_attributes(runtime)
            return run_execution.calculate_segment(payload, runtime=runtime).model_dump(
                mode="python"
            )
    finally:
        runtime.shutdown()


@stop_fetching_inputs_after_interruption(modal.experimental.stop_fetching_inputs)
def _run_single_simulation_us(
    payload: dict,
    context: dict,
    *,
    observability_context: dict | None = None,
) -> dict:
    """Calculate one US simulation and return its artifact descriptor.

    A ``context`` naming a simulation run claims that run under this call's
    Modal call ID; a simulation started on its own, without an output plan,
    is planned here. A ``context`` naming a cliff result instead calculates
    the cliff gap and share of that result's simulation run, ``payload``,
    and records them on the result (``run_execution.cliff_results``).
    """
    runtime = init_process_observability(
        service_name="policyengine-v2-economy-us-worker",
        service_role="v2_economy_simulation_worker",
        platform="modal",
        environment=os.getenv("MODAL_ENVIRONMENT", "local"),
        service_version=RESOLVED_BUNDLE.bundle.policyengine_version,
    )

    # Read inside ``try``, so the runtime is shut down whatever happens.
    simulation_run_id = None

    def segmented_calculator(
        simulation: PlannedSimulationExecutionInput,
        cancellation_requested: Callable[[], bool],
    ) -> SimulationCalculation:
        return run_execution.run_segmented_simulation(
            simulation,
            app_name=APP_NAME,
            runtime=runtime,
            cancellation_requested=cancellation_requested,
            simulation_run_id=simulation_run_id,
        )

    try:
        modal_call_id = modal.current_function_call_id()
        simulation_run_id = run_execution.simulation_run_named_by(context)
        propagated = normalize_observability_context(observability_context)
        with runtime.operation(
            V2_SIMULATION_STAGES.name(Stage.V2_SIMULATION_EXECUTION),
            attributes={
                "runner_name": "v2",
                "modal_app_name": APP_NAME,
                "simulation_role": payload.get("role"),
                **run_execution.simulation_worker_record_attributes(
                    context, modal_call_id
                ),
            },
            remote_context=propagated,
        ):
            _CONTAINER_CALLS.set_call_attributes(runtime)
            return run_execution.run_single_simulation(
                payload,
                context,
                required_country="us",
                dependencies=run_execution.SimulationWorkerDependencies(
                    segmented_calculator=segmented_calculator,
                    runtime=runtime,
                ),
                modal_call_id=modal_call_id,
            )
    finally:
        runtime.shutdown()


@stop_fetching_inputs_after_interruption(modal.experimental.stop_fetching_inputs)
def _run_single_simulation_uk(
    payload: dict,
    context: dict,
    *,
    observability_context: dict | None = None,
) -> dict:
    """Calculate one UK simulation and return its artifact descriptor.

    A ``context`` naming a simulation run claims that run under this call's
    Modal call ID; a simulation started on its own, without an output plan,
    is planned here. A ``context`` naming a cliff result instead calculates
    the cliff gap and share of that result's simulation run, ``payload``,
    and records them on the result (``run_execution.cliff_results``).
    """
    runtime = init_process_observability(
        service_name="policyengine-v2-economy-uk-worker",
        service_role="v2_economy_simulation_worker",
        platform="modal",
        environment=os.getenv("MODAL_ENVIRONMENT", "local"),
        service_version=RESOLVED_BUNDLE.bundle.policyengine_version,
    )

    # Read inside ``try``, so the runtime is shut down whatever happens.
    simulation_run_id = None

    def segmented_calculator(
        simulation: PlannedSimulationExecutionInput,
        cancellation_requested: Callable[[], bool],
    ) -> SimulationCalculation:
        return run_execution.run_segmented_simulation(
            simulation,
            app_name=APP_NAME,
            runtime=runtime,
            cancellation_requested=cancellation_requested,
            simulation_run_id=simulation_run_id,
        )

    try:
        modal_call_id = modal.current_function_call_id()
        simulation_run_id = run_execution.simulation_run_named_by(context)
        propagated = normalize_observability_context(observability_context)
        with runtime.operation(
            V2_SIMULATION_STAGES.name(Stage.V2_SIMULATION_EXECUTION),
            attributes={
                "runner_name": "v2",
                "modal_app_name": APP_NAME,
                "simulation_role": payload.get("role"),
                **run_execution.simulation_worker_record_attributes(
                    context, modal_call_id
                ),
            },
            remote_context=propagated,
        ):
            _CONTAINER_CALLS.set_call_attributes(runtime)
            return run_execution.run_single_simulation(
                payload,
                context,
                required_country="uk",
                dependencies=run_execution.SimulationWorkerDependencies(
                    segmented_calculator=segmented_calculator,
                    runtime=runtime,
                ),
                modal_call_id=modal_call_id,
            )
    finally:
        runtime.shutdown()


class _V2RandomReseededAfterRestore:
    """Base of every v2 class restored from a memory snapshot.

    Modal runs ``snap=True`` hooks in every container that isn't restored, and
    takes the memory snapshot from such a container when it starts it with
    snapshots enabled; ``snap=False`` hooks run after each restore.
    Observability is configured in a call instead, after the restore (in each
    simulation worker call, and at a household container's first call), so
    each restored container reports its own process identity.
    """

    @modal.enter(snap=False)
    def reseed_random_after_restore(self) -> None:
        """Give each restored container its own random sequence.

        The snapshot holds the state of Python's ``random`` module, and Python
        reseeds it only after a fork, so every restored container would draw
        the same numbers: OpenTelemetry's span IDs, for one, and the delays of
        the database and dataset download retries.
        """
        random.seed()


class _V2CountryModelsLoadedBeforeSnapshot(_V2RandomReseededAfterRestore):
    """Base of the v2 simulation workers: loads the models before the snapshot.

    Every container restored from the snapshot starts with the loaded models
    in memory. The hook also runs one warm-up calculation of the worker's
    country in a container Modal snapshots (``v2_snapshot_warm_up``). Each
    deployment calls ``describe_container_start`` so Modal takes the
    snapshots before the first report.
    """

    # The image's own country: a failed import of one country's models can't
    # affect the other country's workers. Annotated with names Python can
    # resolve when it runs, since Modal reads class annotations.
    snapshot_countries: ClassVar[tuple[str, ...]] = ()

    @modal.enter(snap=True)
    def load_country_models(self) -> None:
        """Load the country models, the US SPM capability, and run a warm-up."""
        _CONTAINER_CALLS.try_record_snapshot_hook()
        preload_country_models(self.snapshot_countries)
        warm_up_first_calculation(self.snapshot_countries)

    @modal.method()
    def describe_container_start(self) -> dict[str, object]:
        """Hold this container, then say how it started; calculates nothing.

        Called by each deployment (``src/modal/utils/take_v2_worker_snapshots.py``):
        a call makes Modal start a container of the class, which takes a
        snapshot when none exists. It holds the container for
        ``CONTAINER_START_HOLD_SECONDS``, so the deployment's other calls need
        containers of their own. No container call: it writes no record, and a
        report's first call here is still number 1.
        """
        time.sleep(CONTAINER_START_HOLD_SECONDS)
        return {
            "modal_task_id": os.environ.get("MODAL_TASK_ID"),
            "container_start": _CONTAINER_CALLS.container_start().value,
            "policyengine_version": RESOLVED_BUNDLE.bundle.policyengine_version,
        }


@app.cls(**_SEGMENT_WORKER_OPTIONS, enable_memory_snapshot=True)
class SimulationSegmentWorkerUS(_V2CountryModelsLoadedBeforeSnapshot):
    """Calculates the region-group segments of segmented US simulations.

    A separate class from ``SimulationWorkerUS``, so the segments draw from
    their own container pool: a US simulation waiting on its segments must
    never share a bounded pool with them.
    """

    snapshot_countries = ("us",)

    @modal.method()
    def run_single_simulation_segment_us(
        self,
        payload: dict,
        *,
        observability_context: dict | None = None,
        simulation_run_id: str | None = None,
    ) -> dict:
        """Calculate one segment (see ``_run_single_simulation_segment``)."""
        return _run_single_simulation_segment(
            "us",
            payload,
            observability_context=observability_context,
            simulation_run_id=simulation_run_id,
        )


@app.cls(**_UK_SEGMENT_WORKER_OPTIONS, enable_memory_snapshot=True)
class SimulationSegmentWorkerUK(_V2CountryModelsLoadedBeforeSnapshot):
    """Calculates the parts of UK-wide simulations calculated in parts.

    The UK counterpart of ``SimulationSegmentWorkerUS``: its own container
    pool, on the UK worker image, with the UK models in its snapshot.
    """

    snapshot_countries = ("uk",)

    @modal.method()
    def run_single_simulation_segment_uk(
        self,
        payload: dict,
        *,
        observability_context: dict | None = None,
        simulation_run_id: str | None = None,
    ) -> dict:
        """Calculate one part (see ``_run_single_simulation_segment``)."""
        return _run_single_simulation_segment(
            "uk",
            payload,
            observability_context=observability_context,
            simulation_run_id=simulation_run_id,
        )


@app.cls(**_US_SIMULATION_WORKER_OPTIONS, enable_memory_snapshot=True)
class SimulationWorkerUS(_V2CountryModelsLoadedBeforeSnapshot):
    """Calculates US simulations, cliff calculations included."""

    snapshot_countries = ("us",)

    @modal.method()
    def run_single_simulation_us(
        self,
        payload: dict,
        context: dict,
        *,
        observability_context: dict | None = None,
    ) -> dict:
        """Calculate one US simulation (see ``_run_single_simulation_us``)."""
        return _run_single_simulation_us(
            payload, context, observability_context=observability_context
        )


@app.cls(**_UK_SIMULATION_WORKER_OPTIONS, enable_memory_snapshot=True)
class SimulationWorkerUK(_V2CountryModelsLoadedBeforeSnapshot):
    """Calculates UK simulations, cliff calculations included.

    A UK-wide simulation the split rule accepts is calculated in parts on
    ``SimulationSegmentWorkerUK`` (``run_execution.run_segmented_simulation``).
    """

    snapshot_countries = ("uk",)

    @modal.method()
    def run_single_simulation_uk(
        self,
        payload: dict,
        context: dict,
        *,
        observability_context: dict | None = None,
    ) -> dict:
        """Calculate one UK simulation (see ``_run_single_simulation_uk``)."""
        return _run_single_simulation_uk(
            payload, context, observability_context=observability_context
        )


@app.function(
    image=coordinator_image,
    cpu=2.0,
    memory=8192,
    # The shared child-wait window (the longest simulation worker timeout)
    # and time to aggregate and record the report.
    timeout=COORDINATOR_TIMEOUT_SECONDS,
    retries=0,
    # One US nationwide district map's 51 state reports, three budget
    # windows at ten years each, and 37 other reports: more than the 100
    # reports at once API v1's simulation worker runs.
    max_containers=118,
    secrets=report_run_writer_secrets,
)
def coordinate_report(
    payload: dict,
    context: dict,
    *,
    observability_context: dict | None = None,
) -> dict:
    """Run one API v2 report: reuse or fan out its simulations, aggregate, record.

    ``context`` names the report's report run: the coordinator claims it
    under its Modal call ID, uses the stored output of each simulation run
    that already succeeded, and starts a worker for each other one, which
    claims its own simulation run. A report run another call holds, or one
    already finished, returns a ``deduplicated`` marker instead. Its record
    names the report's country, region, breakdown, scope, year and report
    type, as API v1's run records do, and the app and .py version serving
    it, as the workers' do.
    """
    coordinator_invocation_id = modal.current_function_call_id()
    if coordinator_invocation_id is None:
        msg = "Modal coordinator invocation identifier is unavailable"
        raise RuntimeError(msg)
    runtime = init_process_observability(
        service_name="policyengine-v2-economy-coordinator",
        service_role="v2_economy_coordinator",
        platform="modal",
        environment=os.getenv("MODAL_ENVIRONMENT", "local"),
        service_version=RESOLVED_BUNDLE.bundle.policyengine_version,
    )
    try:
        propagated = normalize_observability_context(observability_context)
        with runtime.operation(
            V2_CANONICAL_REPORT_STAGES.name(Stage.V2_COORDINATOR_EXECUTION),
            attributes={
                "runner_name": "v2",
                "modal_app_name": APP_NAME,
                # Log queries written while a comparison also ran still
                # select API v2's reports by this value.
                "execution_mode": "authoritative",
                **run_execution.report_record_attributes(payload),
                **run_execution.operation_record_attributes(
                    "report_runs",
                    run_execution.report_run_named_by(context),
                    coordinator_invocation_id,
                ),
            },
            remote_context=propagated,
        ):
            # A call naming a budget window's year marks the window running
            # and starts its waiting years before the report runs, and starts
            # the window's next years again when the year ends.
            return run_execution.coordinate_window_year(
                lambda: run_execution.coordinate_report(
                    payload,
                    context,
                    invocation=run_execution.CoordinatorInvocation(
                        application_name=APP_NAME,
                        invocation_id=coordinator_invocation_id,
                    ),
                    dependencies=run_execution.CoordinatorDependencies(runtime=runtime),
                ),
                payload=payload,
                context=context,
                windows=lambda: report_run_access.budget_window_store(runtime),
                observability_context=runtime.capture_context,
            )
    finally:
        runtime.shutdown()


# The household classes' options; their sizing is in
# src/modal/v2_worker_resources.py.
_HOUSEHOLD_OPTIONS: dict[str, Any] = {
    "image": household_image,
    **HOUSEHOLD_WORKER_RESOURCES,
    "secrets": [modal_worker_database_secret],
}
# The containers each household class keeps running, and how long extra ones
# stay idle, from the deploy's settings for its environment
# (src/modal/v2_household_scaling.py): one per country in production.
HOUSEHOLD_FUNCTION_SCALING = household_function_scaling(
    os.environ, max_containers=HOUSEHOLD_WORKER_RESOURCES["max_containers"]
)


def _build_household_runtime(country: CountryId) -> ObservabilityRuntime:
    return init_process_observability(
        service_name=f"policyengine-v2-household-{country}-worker",
        service_role="v2_household_worker",
        platform="modal",
        environment=os.getenv("MODAL_ENVIRONMENT", "local"),
    )


# Each household container's observability runtime: built at the container's
# first call, never in the snapshot hook, and never shut down by a call, so no
# answer waits for its telemetry to be sent
# (src/modal/container_observability.py).
_HOUSEHOLD_OBSERVABILITY = {
    country: ContainerObservability(partial(_build_household_runtime, country))
    for country in ("us", "uk")
}


def _run_household_calculation(  # noqa: PLR0913  # the country, the payload and each row a call may name
    country: CountryId,
    payload: dict,
    *,
    observability_context: dict | None,
    household_job_id: str | None,
    household_report_run_id: str | None = None,
    household_run_calculation_id: str | None = None,
) -> dict:
    """Run one household call (``v2_household_calls.run_household_call``).

    The call uses its container's observability runtime and leaves it open,
    and records how the container started and the call's number in it.
    """
    return run_household_call(
        country,
        payload,
        runtime=_HOUSEHOLD_OBSERVABILITY[country].runtime(),
        application_name=APP_NAME,
        modal_call_id=modal.current_function_call_id(),
        container_calls=_CONTAINER_CALLS,
        observability_context=observability_context,
        household_job_id=household_job_id,
        household_report_run_id=household_report_run_id,
        household_run_calculation_id=household_run_calculation_id,
    )


class _V2HouseholdModelLoadedBeforeSnapshot(_V2RandomReseededAfterRestore):
    """Base of the household classes: loads the household model before the snapshot.

    Every container restored from the snapshot starts with the country's
    household model in memory, and, where Modal took the snapshot after the
    hook's current-law calculation, with that calculation's one-time work
    done (``src/modal/v2_household_snapshot.py``).
    """

    # The class's own country. Annotated with names Python can resolve when it
    # runs, since Modal reads class annotations.
    snapshot_country: ClassVar[str] = ""

    @modal.enter(snap=True)
    def load_household_model(self) -> None:
        """Load the country's household model, and calculate once where snapshotted."""
        _CONTAINER_CALLS.try_record_snapshot_hook()
        load_household_model_before_snapshot(
            self.snapshot_country, application_name=APP_NAME
        )


@app.cls(
    **_HOUSEHOLD_OPTIONS, **HOUSEHOLD_FUNCTION_SCALING, enable_memory_snapshot=True
)
class HouseholdWorkerUS(_V2HouseholdModelLoadedBeforeSnapshot):
    """Calculates US households: household jobs, report runs and extra calculations."""

    snapshot_country = "us"

    @modal.method()
    def calculate_household_us(
        self,
        payload: dict,
        *,
        observability_context: dict | None = None,
        household_job_id: str | None = None,
        household_report_run_id: str | None = None,
        household_run_calculation_id: str | None = None,
    ) -> dict:
        """Calculate one US household call (see ``run_household_call``)."""
        return _run_household_calculation(
            "us",
            payload,
            observability_context=observability_context,
            household_job_id=household_job_id,
            household_report_run_id=household_report_run_id,
            household_run_calculation_id=household_run_calculation_id,
        )


@app.cls(
    **_HOUSEHOLD_OPTIONS, **HOUSEHOLD_FUNCTION_SCALING, enable_memory_snapshot=True
)
class HouseholdWorkerUK(_V2HouseholdModelLoadedBeforeSnapshot):
    """Calculates UK households: household jobs, report runs and extra calculations."""

    snapshot_country = "uk"

    @modal.method()
    def calculate_household_uk(
        self,
        payload: dict,
        *,
        observability_context: dict | None = None,
        household_job_id: str | None = None,
        household_report_run_id: str | None = None,
        household_run_calculation_id: str | None = None,
    ) -> dict:
        """Calculate one UK household call (see ``run_household_call``)."""
        return _run_household_calculation(
            "uk",
            payload,
            observability_context=observability_context,
            household_job_id=household_job_id,
            household_report_run_id=household_report_run_id,
            household_run_calculation_id=household_run_calculation_id,
        )
