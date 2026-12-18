"""Runtime interfaces and concrete dependency construction for Stage 12."""

from __future__ import annotations

import os
from dataclasses import dataclass
from importlib import import_module
from typing import Any, Protocol

from policyengine_simulation_executor.stage12_artifacts import (
    SimulationOutputBucket,
    Stage12ArtifactStore,
)

from .worker_lookup import deployed_worker


class ChildCall(Protocol):
    """Handle to a spawned child simulation, such as a ``modal.FunctionCall``."""

    object_id: str

    def get(self, *, timeout: float | None = None) -> object:
        """Wait up to ``timeout`` seconds (indefinitely if None) for the result."""
        ...

    def cancel(self) -> None:
        """Ask the platform to stop the child call."""
        ...


@dataclass(frozen=True)
class ChildSpawnRequest:
    """One child simulation to start: the deployed function and its arguments."""

    application_name: str
    function_name: str
    environment: str
    simulation: dict[str, Any]
    context: dict[str, Any]
    observability_context: dict[str, Any] | None


class ChildInvoker(Protocol):
    """Launcher for child simulation functions that can reattach to running calls."""

    def spawn(self, request: ChildSpawnRequest) -> ChildCall:
        """Start the named deployed function on one simulation without waiting."""
        ...

    def restore(self, invocation_id: str) -> ChildCall:
        """Return a handle to a call previously started, by its invocation id."""
        ...


class ModalChildInvoker:
    """``ChildInvoker`` backed by the workers deployed to Modal."""

    def spawn(self, request: ChildSpawnRequest) -> ChildCall:
        """Look up ``function_name`` in ``application_name`` and spawn it.

        A simulation worker is a method of a Modal class, and the name stored
        in the context is the method's (``deployed_worker``).
        """
        function = deployed_worker(
            import_module("modal"),
            request.application_name,
            request.function_name,
            environment_name=request.environment,
        )
        return function.spawn(
            request.simulation,
            request.context,
            observability_context=request.observability_context,
        )

    def restore(self, invocation_id: str) -> ChildCall:
        """Return the ``modal.FunctionCall`` with this id."""
        modal: Any = import_module("modal")
        return modal.FunctionCall.from_id(invocation_id)


# The bucket a report run's simulation output files are kept in: the
# Stage 12 runtime Modal secret holds it, from the GitHub environment
# variable of the same name.
SIMULATION_OUTPUT_BUCKET_ENV = "V2_SIMULATION_OUTPUT_BUCKET"


def artifact_store() -> Stage12ArtifactStore:
    """Build the store for ``STAGE12_ARTIFACT_BUCKET``; ValueError if it is unset.

    The store names each artifact's digest in its key, and keeps simulation
    output files in ``V2_SIMULATION_OUTPUT_BUCKET``, where nothing is
    deleted. Without that variable it raises ValueError rather than keep
    them in the artifact bucket, which deletes them after 30 days.
    """
    output_bucket = os.environ.get(SIMULATION_OUTPUT_BUCKET_ENV, "")
    if not output_bucket:
        msg = f"a Stage 12 call requires {SIMULATION_OUTPUT_BUCKET_ENV}"
        raise ValueError(msg)
    return Stage12ArtifactStore(
        os.environ.get("STAGE12_ARTIFACT_BUCKET", ""),
        simulation_outputs=SimulationOutputBucket(output_bucket),
    )
