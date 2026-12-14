"""A v2 worker's economy functions, and starting their calls.

The economy routes run a request on the v2 version manifest's worker for the
.py version the request names, or on its default (``requested_versions``): the
Modal application deployed for that version, which names its report
coordinator, each country's simulation function, and the bundle they run.
A report run is calculated by the coordinator, which starts a simulation
function for each simulation run it doesn't reuse; a standalone simulation
run is calculated by the simulation function alone, and so is a simulation
run's cliff calculation, by the same function in its cliff mode. Each is called by name
with ``spawn``, so a route waits only for Modal to accept the call, and is
given the run IDs it claims and records, never a Stage 12 evaluation
record. The simulation function is a method of a Modal class, whose
containers restore from a memory snapshot with the models loaded, and is
started only through that class; apps deployed before the classes define it
only as a plain function, so a request for one of them can't start it.

This is the economy path's own Modal access, apart from the Stage 12
comparison path's.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol

import modal
from policyengine_simulation_contract.stage12_manifest import (
    V2ManifestLoader,
    manifest_digest,
)
from policyengine_simulation_contract.stage12_simulation_workers import (
    worker_class_name,
)
from policyengine_simulation_persistence import RunVersions

from policyengine_simulation_entry.household_workers import (
    VersionManifestUnavailableError,
)
from policyengine_simulation_entry.requested_versions import requested_worker

if TYPE_CHECKING:
    from policyengine_simulation_contract.stage12_bundle import Stage12CountryBundle
    from policyengine_simulation_contract.stage12_manifest import (
        LocalAreaReports,
        V2ManifestStore,
        V2VersionManifest,
    )

    from policyengine_simulation_entry.requested_versions import RequestedVersions


class EconomyWorkerUnavailableError(LookupError):
    """The requested v2 worker cannot calculate the country's economy runs."""


@dataclass(frozen=True)
class EconomyWorker:
    """A country's economy functions in one v2 worker, and its bundle.

    ``version`` is the worker's .py version, and ``version_manifest_sha256``
    the digest of the manifest it was read from.
    ``local_area_reports`` is the country's declaration of the local-area
    report runs the coordinator runs, and the dataset it runs them on; None
    when it runs none.
    """

    version: str
    version_manifest_sha256: str
    application_name: str
    coordinator_callable: str
    simulation_callable: str
    bundle_manifest_sha256: str
    policyengine_version: str
    country: Stage12CountryBundle
    local_area_reports: LocalAreaReports | None = None

    @property
    def versions(self) -> RunVersions:
        """Return the versions every run this worker calculates records."""
        return RunVersions(
            country_package_version=self.country.country_package_version,
            policyengine_version=self.policyengine_version,
        )


def economy_worker(
    manifest: V2VersionManifest, country: str, requested: RequestedVersions
) -> EconomyWorker:
    """Return the requested worker's economy functions for ``country``.

    Raise RequestedVersionsRefusedError when no worker has the requested
    versions, and EconomyWorkerUnavailableError when that worker cannot
    calculate the country's economy runs.
    """
    worker = requested_worker(manifest, country, requested)
    version = worker.bundle.policyengine_version
    country_worker = worker.economy_worker(country)
    country_bundle = next(
        (item for item in worker.bundle.countries if item.country == country), None
    )
    if (
        country_worker is None
        or country_worker.single_simulation_callable is None
        or country_bundle is None
    ):
        msg = (
            f"the v2 worker for .py {version} cannot calculate economy runs "
            f"for {country}"
        )
        raise EconomyWorkerUnavailableError(msg)
    return EconomyWorker(
        version=version,
        version_manifest_sha256=manifest_digest(manifest),
        application_name=worker.application_name,
        coordinator_callable=worker.report_coordinator_callable,
        simulation_callable=country_worker.single_simulation_callable,
        bundle_manifest_sha256=worker.bundle_manifest_sha256,
        policyengine_version=version,
        country=country_bundle,
        local_area_reports=country_worker.local_area_reports,
    )


class EconomyWorkerSource(Protocol):
    """Find a requested worker's economy functions (``ManifestEconomyWorkers``)."""

    def worker(self, country: str, requested: RequestedVersions) -> EconomyWorker:
        """Return the country's economy functions, or raise why there are none."""
        ...


class ManifestEconomyWorkers:
    """Find economy functions in the v2 version manifest's workers.

    Each lookup reads the manifest, which is small, so a moved default is
    used at once. The loader keeps its last valid copy for a stored value
    that does not validate; a store that cannot be read is unavailable.
    """

    def __init__(self, store: V2ManifestStore) -> None:
        """Read the manifest from ``store``; nothing is read until a lookup."""
        self._loader = V2ManifestLoader(store)

    @classmethod
    def from_modal(
        cls, *, manifest_name: str, environment: str
    ) -> ManifestEconomyWorkers:
        """Read the manifest from its Modal Dict, which must already exist."""
        return cls(
            modal.Dict.from_name(
                manifest_name, environment_name=environment, create_if_missing=False
            )
        )

    def worker(self, country: str, requested: RequestedVersions) -> EconomyWorker:
        """Return the requested worker's economy functions for ``country``.

        Raise as ``economy_worker`` does, and VersionManifestUnavailableError
        when the manifest cannot be read.
        """
        try:
            manifest = self._loader.load()
        # Modal raises its own errors, and any of them means the same here.
        except Exception as error:
            msg = "the v2 version manifest could not be read"
            raise VersionManifestUnavailableError(msg) from error
        return economy_worker(manifest, country, requested)


class EconomyRunCaller(Protocol):
    """Start the Modal call that calculates a run (``ModalEconomyRunCaller``)."""

    async def start_report_run(
        self,
        worker: EconomyWorker,
        report_payload: dict[str, Any],
        context_payload: dict[str, Any],
        *,
        observability_context: dict[str, Any] | None,
    ) -> str:
        """Start the report run's coordinator and return its Modal call ID."""
        ...

    async def start_simulation_run(
        self,
        worker: EconomyWorker,
        simulation_payload: dict[str, Any],
        context_payload: dict[str, Any],
        *,
        observability_context: dict[str, Any] | None,
    ) -> str:
        """Start the standalone simulation run's function; return its call ID."""
        ...

    async def start_cliff_calculation(
        self,
        worker: EconomyWorker,
        simulation_payload: dict[str, Any],
        context_payload: dict[str, Any],
        *,
        observability_context: dict[str, Any] | None,
    ) -> str:
        """Start a simulation run's cliff calculation; return its call ID."""
        ...


class ModalEconomyRunCaller:
    """Start economy calls on Modal, by application and function name."""

    def __init__(self, environment: str) -> None:
        """Look up the functions in this Modal environment."""
        self._environment = environment

    async def start_report_run(
        self,
        worker: EconomyWorker,
        report_payload: dict[str, Any],
        context_payload: dict[str, Any],
        *,
        observability_context: dict[str, Any] | None,
    ) -> str:
        """Start the coordinator with the report and its run IDs; return its call ID.

        Raise RuntimeError when Modal returns no call ID.
        """
        return await self._spawn(
            worker,
            worker.coordinator_callable,
            report_payload,
            context_payload,
            observability_context=observability_context,
        )

    async def start_simulation_run(
        self,
        worker: EconomyWorker,
        simulation_payload: dict[str, Any],
        context_payload: dict[str, Any],
        *,
        observability_context: dict[str, Any] | None,
    ) -> str:
        """Start the simulation function with its run's ID; return its call ID.

        Raise RuntimeError when Modal returns no call ID.
        """
        return await self._spawn_simulation_worker(
            worker,
            simulation_payload,
            context_payload,
            observability_context=observability_context,
        )

    async def start_cliff_calculation(
        self,
        worker: EconomyWorker,
        simulation_payload: dict[str, Any],
        context_payload: dict[str, Any],
        *,
        observability_context: dict[str, Any] | None,
    ) -> str:
        """Start the simulation function on a run's cliff calculation; return its ID.

        The context names the cliff calculation, which the function claims
        and records. Raise RuntimeError when Modal returns no call ID.
        """
        return await self._spawn_simulation_worker(
            worker,
            simulation_payload,
            context_payload,
            observability_context=observability_context,
        )

    async def _spawn_simulation_worker(
        self,
        worker: EconomyWorker,
        payload: dict[str, Any],
        context_payload: dict[str, Any],
        *,
        observability_context: dict[str, Any] | None,
    ) -> str:
        """Start the simulation worker's method on its class; return its call ID.

        The worker is reached only through its class. Modal looks the class up
        when the method spawns, so an app without it, such as one deployed
        before the workers were classes, fails the spawn with Modal's
        ``NotFoundError``. A name with no class is started as a function.
        """
        class_name = worker_class_name(worker.simulation_callable)
        if class_name is None:
            return await self._spawn(
                worker,
                worker.simulation_callable,
                payload,
                context_payload,
                observability_context=observability_context,
            )
        worker_class = modal.Cls.from_name(
            worker.application_name,
            class_name,
            environment_name=self._environment,
        )
        return await self._spawn_call(
            getattr(worker_class(), worker.simulation_callable),
            worker.simulation_callable,
            payload,
            context_payload,
            observability_context=observability_context,
        )

    async def _spawn(
        self,
        worker: EconomyWorker,
        function_name: str,
        payload: dict[str, Any],
        context_payload: dict[str, Any],
        *,
        observability_context: dict[str, Any] | None,
    ) -> str:
        function = modal.Function.from_name(
            worker.application_name,
            function_name,
            environment_name=self._environment,
        )
        return await self._spawn_call(
            function,
            function_name,
            payload,
            context_payload,
            observability_context=observability_context,
        )

    @staticmethod
    async def _spawn_call(
        function: modal.Function,
        function_name: str,
        payload: dict[str, Any],
        context_payload: dict[str, Any],
        *,
        observability_context: dict[str, Any] | None,
    ) -> str:
        call = await function.spawn.aio(
            payload, context_payload, observability_context=observability_context
        )
        call_id = getattr(call, "object_id", None)
        if not isinstance(call_id, str) or not call_id:
            msg = f"Modal returned no call ID for {function_name}'s call"
            raise RuntimeError(msg)
        return call_id
