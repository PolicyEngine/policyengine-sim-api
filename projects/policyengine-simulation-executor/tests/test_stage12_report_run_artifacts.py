"""Artifact keys that name their content, for calls Modal may restart."""

from __future__ import annotations

from hashlib import sha256

from fixtures.fake_object_store import InMemoryObjectStore
from policyengine_simulation_contract.stage12_execution import SimulationRole
from policyengine_simulation_executor.stage12_artifacts import Stage12ArtifactStore
from stage12_runtime_support import planned_simulation

PREFIX = "stage-12-runs/staging/2026/11/report-run"


def test_a_planned_input_names_its_digest() -> None:
    # Every store names each file's digest in its key: no form writes fixed keys.
    store = Stage12ArtifactStore("private-stage12", store=InMemoryObjectStore())
    reform = planned_simulation(SimulationRole.REFORM)

    planned_input = store.write_input(prefix=PREFIX, simulation=reform)

    assert planned_input.uri == (
        f"gs://private-stage12/{PREFIX}/inputs/reform-"
        f"{planned_input.content_sha256}.json"
    )
    assert (
        sha256(store.read(planned_input.uri)).hexdigest()
        == planned_input.content_sha256
    )
