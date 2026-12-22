"""Artifact keys that name their content, for calls Modal may restart."""

from __future__ import annotations

from hashlib import sha256

from fixtures.fake_object_store import InMemoryObjectStore
from policyengine_simulation_contract.run_contracts import SimulationRole
from policyengine_simulation_executor.run_files import RunFileStore
from run_execution_support import planned_simulation

PREFIX = "run-inputs/staging/2026/11/report-run"


def test_a_planned_input_names_its_digest() -> None:
    # Every store names each file's digest in its key: no form writes fixed keys.
    store = RunFileStore("private-run-inputs", store=InMemoryObjectStore())
    reform = planned_simulation(SimulationRole.REFORM)

    planned_input = store.write_input(prefix=PREFIX, simulation=reform)

    assert planned_input.uri == (
        f"gs://private-run-inputs/{PREFIX}/inputs/reform-"
        f"{planned_input.content_sha256}.json"
    )
    assert (
        sha256(store.read(planned_input.uri)).hexdigest()
        == planned_input.content_sha256
    )
