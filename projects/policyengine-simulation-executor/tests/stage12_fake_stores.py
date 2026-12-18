"""An in-memory artifact store for the Stage 12 tests."""

from __future__ import annotations

from hashlib import sha256

import pandas as pd
from policyengine_simulation_contract.stage12_execution import (
    ArtifactMediaType,
    ArtifactReference,
    SimulationArtifactDescriptor,
    stage12_output_plan_sha256,
)
from policyengine_simulation_executor.stage12_artifacts import (
    Stage12ArtifactStore,
    serialize_simulation_frames,
)
from stage12_runtime_support import shared_output_plan

# A report run's output files go to this bucket; every other artifact the
# fake stores names the bucket "private".
SIMULATION_OUTPUT_BUCKET = "private-simulation-outputs"


class FakeArtifacts:
    def __init__(self):
        self.payloads = {}
        self.input_writes = []
        # Each report run's output write: its environment and simulation run.
        self.simulation_run_outputs = []

    def write_input(self, *, prefix, simulation):
        self.input_writes.append((prefix, simulation.role))

    def add_simulation(self, simulation, frames=None):
        payload, row_identity = serialize_simulation_frames(
            frames or simulation_frames()
        )
        digest = sha256(payload).hexdigest()
        uri = f"gs://private/{simulation.role.value}.parquet"
        self.payloads[uri] = payload
        return SimulationArtifactDescriptor(
            evaluation_id=simulation.evaluation_id,
            simulation_execution_id=simulation.simulation_execution_id,
            role=simulation.role,
            artifact=ArtifactReference(
                uri=uri,
                media_type=ArtifactMediaType.PARQUET,
                content_sha256=digest,
                size_bytes=len(payload),
            ),
            output_plan_sha256=stage12_output_plan_sha256(shared_output_plan()),
            row_identity=row_identity,
            bundle=simulation.bundle,
        )

    # The real store's check of the simulation run a call names, so the
    # tests that use this fake check where a report run's output file goes.
    write_simulation_output = Stage12ArtifactStore.write_simulation_output

    def write_simulation_run_output(self, location, *, simulation, frames, **metadata):
        """Store a report run's output in the fake simulation output bucket."""
        self.simulation_run_outputs.append(
            (location.environment, location.simulation_run_id)
        )
        return self._store_simulation(
            f"gs://{SIMULATION_OUTPUT_BUCKET}/{location.environment}/"
            f"{location.simulation_run_id}.parquet",
            simulation,
            frames,
            **metadata,
        )

    def _store_simulation(
        self,
        uri,
        simulation,
        frames,
        *,
        calculation_provenance=None,
        uk_local_authority_metadata=None,
    ):
        payload, row_identity = serialize_simulation_frames(
            frames,
            calculation_provenance=calculation_provenance,
            uk_local_authority_metadata=uk_local_authority_metadata,
        )
        self.payloads[uri] = payload
        descriptor = SimulationArtifactDescriptor(
            evaluation_id=simulation.evaluation_id,
            simulation_execution_id=simulation.simulation_execution_id,
            role=simulation.role,
            artifact=ArtifactReference(
                uri=uri,
                media_type=ArtifactMediaType.PARQUET,
                content_sha256=sha256(payload).hexdigest(),
                size_bytes=len(payload),
            ),
            # As the real store, the plan the worker was given.
            output_plan_sha256=stage12_output_plan_sha256(
                getattr(simulation, "output_plan", None) or shared_output_plan()
            ),
            row_identity=row_identity,
            bundle=simulation.bundle,
        )
        return descriptor.model_copy(
            update={"calculation_provenance": calculation_provenance}
        )

    def read(self, uri):
        return self.payloads[uri]


def simulation_frames(value=100.0):
    return {
        "household": pd.DataFrame(
            {"household_id": [1], "household_net_income": [value]}
        ),
        "person": pd.DataFrame({"person_id": [1], "household_id": [1], "age": [40]}),
    }
