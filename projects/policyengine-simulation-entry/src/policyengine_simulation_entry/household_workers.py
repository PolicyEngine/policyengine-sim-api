"""A v2 worker's household functions, and starting their calls.

The household routes run a request on the v2 version manifest's worker for
the .py version the request names, or on its default (``requested_versions``):
the Modal application deployed for that version, which names each country's
household function and the bundle it runs. A calculation's request carries
that bundle, and the household function refuses any other. The manifest is a
Modal Dict, read through the contract's ``V2ManifestLoader``. Each call starts
with ``spawn``, so the route waits only for Modal to accept it, on the method
of the function's name on its country's Modal class, whose containers start
from a memory snapshot with the household model loaded. The method is
reached only through its class: an app deployed before the classes, which
has only a plain function of that name, can't serve household calculations.

This is the household path's own Modal access, apart from the Stage 12
comparison path's.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol

import modal
from policyengine_simulation_contract.household_execution import (
    HouseholdBundleProvenance,
    household_worker_class_name,
)
from policyengine_simulation_contract.stage12_manifest import V2ManifestLoader

from policyengine_simulation_entry.requested_versions import requested_worker

if TYPE_CHECKING:
    from uuid import UUID

    from policyengine_simulation_contract.stage12_manifest import (
        V2ManifestStore,
        V2VersionManifest,
    )

    from policyengine_simulation_entry.requested_versions import RequestedVersions


class HouseholdFunctionUnavailableError(LookupError):
    """The requested v2 worker has no household function for the country."""


class VersionManifestUnavailableError(RuntimeError):
    """The v2 version manifest could not be read; ask again later."""


@dataclass(frozen=True)
class HouseholdWorker:
    """A country's household function in one v2 worker, and its bundle."""

    application_name: str
    function_name: str
    bundle: HouseholdBundleProvenance


class HouseholdWorkerSource(Protocol):
    """Find a requested worker's household function (``ManifestHouseholdWorkers``)."""

    def worker(self, country: str, requested: RequestedVersions) -> HouseholdWorker:
        """Return the country's household function, or raise why there is none."""
        ...


class HouseholdFunctionCaller(Protocol):
    """Start one household function call (``ModalHouseholdFunctionCaller``)."""

    async def spawn(
        self,
        worker: HouseholdWorker,
        payload: dict[str, Any],
        *,
        household_job_id: UUID,
        observability_context: dict[str, Any] | None,
    ) -> str:
        """Start the call without waiting for it and return its Modal call ID."""
        ...


class HouseholdReportRunCaller(Protocol):
    """Start one household report run's call (``ModalHouseholdFunctionCaller``)."""

    async def start_report_run(
        self,
        worker: HouseholdWorker,
        payload: dict[str, Any],
        *,
        report_run_id: UUID,
        observability_context: dict[str, Any] | None,
    ) -> str:
        """Start the call without waiting for it and return its Modal call ID."""
        ...


class HouseholdRunCalculationCaller(Protocol):
    """Start an extra calculation's call (``ModalHouseholdFunctionCaller``)."""

    async def start_household_run_calculation(
        self,
        worker: HouseholdWorker,
        payload: dict[str, Any],
        *,
        household_run_calculation_id: UUID,
        observability_context: dict[str, Any] | None,
    ) -> str:
        """Start the call without waiting for it and return its Modal call ID."""
        ...


def household_worker(
    manifest: V2VersionManifest, country: str, requested: RequestedVersions
) -> HouseholdWorker:
    """Return the requested worker's household function for ``country``.

    Raise RequestedVersionsRefusedError when no worker has the requested
    versions, and HouseholdFunctionUnavailableError when that worker has no
    household function for the country.
    """
    worker = requested_worker(manifest, country, requested)
    country_worker = worker.household_worker(country)
    if country_worker is None or country_worker.household_callable is None:
        msg = (
            f"the v2 worker for .py {worker.bundle.policyengine_version} has no "
            f"household function for {country}"
        )
        raise HouseholdFunctionUnavailableError(msg)
    return HouseholdWorker(
        application_name=worker.application_name,
        function_name=country_worker.household_callable,
        bundle=HouseholdBundleProvenance.from_bundle(
            worker.bundle,
            bundle_manifest_sha256=worker.bundle_manifest_sha256,
            country=country,
        ),
    )


class ManifestHouseholdWorkers:
    """Find household functions in the v2 version manifest's workers.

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
    ) -> ManifestHouseholdWorkers:
        """Read the manifest from its Modal Dict, which must already exist."""
        return cls(
            modal.Dict.from_name(
                manifest_name, environment_name=environment, create_if_missing=False
            )
        )

    def worker(self, country: str, requested: RequestedVersions) -> HouseholdWorker:
        """Return the requested worker's household function for ``country``.

        Raise as ``household_worker`` does, and
        VersionManifestUnavailableError when the manifest cannot be read.
        """
        try:
            manifest = self._loader.load()
        # Modal raises its own errors, and any of them means the same here.
        except Exception as error:
            msg = "the v2 version manifest could not be read"
            raise VersionManifestUnavailableError(msg) from error
        return household_worker(manifest, country, requested)


class ModalHouseholdFunctionCaller:
    """Start household calls on Modal, by application and function name.

    A call starts on the method of that name of the country's household
    class.
    """

    def __init__(self, environment: str) -> None:
        """Look up household classes and functions in this Modal environment."""
        self._environment = environment

    async def spawn(
        self,
        worker: HouseholdWorker,
        payload: dict[str, Any],
        *,
        household_job_id: UUID,
        observability_context: dict[str, Any] | None,
    ) -> str:
        """Start the household function's call and return its Modal call ID.

        Raise RuntimeError when Modal returns no call ID.
        """
        return await self._spawn(
            worker,
            payload,
            household_job_id=str(household_job_id),
            observability_context=observability_context,
        )

    async def start_report_run(
        self,
        worker: HouseholdWorker,
        payload: dict[str, Any],
        *,
        report_run_id: UUID,
        observability_context: dict[str, Any] | None,
    ) -> str:
        """Start the household function on a household report run's calculation.

        ``payload`` is the report run's ``HouseholdReportRunCalculation``.
        Return the call's Modal call ID; raise RuntimeError when Modal
        returns none.
        """
        return await self._spawn(
            worker,
            payload,
            household_report_run_id=str(report_run_id),
            observability_context=observability_context,
        )

    async def start_household_run_calculation(
        self,
        worker: HouseholdWorker,
        payload: dict[str, Any],
        *,
        household_run_calculation_id: UUID,
        observability_context: dict[str, Any] | None,
    ) -> str:
        """Start the household function on an extra calculation of a household run.

        ``payload`` is the calculation's ``HouseholdExecutionRequest``.
        Return the call's Modal call ID; raise RuntimeError when Modal
        returns none.
        """
        return await self._spawn(
            worker,
            payload,
            household_run_calculation_id=str(household_run_calculation_id),
            observability_context=observability_context,
        )

    async def _spawn(
        self, worker: HouseholdWorker, payload: dict[str, Any], **keywords: object
    ) -> str:
        household_calculation = self._household_calculation(worker)
        call = await household_calculation.spawn.aio(payload, **keywords)
        call_id = getattr(call, "object_id", None)
        if not isinstance(call_id, str) or not call_id:
            msg = "Modal returned no call ID for the household function's call"
            raise RuntimeError(msg)
        return call_id

    def _household_calculation(self, worker: HouseholdWorker) -> modal.Function:
        """Return the method of the function's name on its household class.

        Modal looks the class up when the method spawns, so an app without
        it, such as one deployed before the household calculations were
        classes, fails the spawn with Modal's ``NotFoundError``. A name the
        contract maps to no class is started as a function of the app.
        """
        class_name = household_worker_class_name(worker.function_name)
        if class_name is None:
            return modal.Function.from_name(
                worker.application_name,
                worker.function_name,
                environment_name=self._environment,
            )
        household_class = modal.Cls.from_name(
            worker.application_name, class_name, environment_name=self._environment
        )
        return getattr(household_class(), worker.function_name)
