"""The context of one API v2 call to a coordinator or worker, and the runs it names."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, model_validator

# Models subclass these bases through the package's path, which ruff.toml
# lists as runtime-evaluated; base.py binds them in the package first.
from policyengine_simulation_contract.stage12_execution import StrictContractModel
from policyengine_simulation_contract.stage12_execution.base import (
    ContractText,
    Sha256Digest,
    SimulationRole,
)


class ReportRunIds(StrictContractModel):
    """The Public API's report run and simulation runs one report call records on.

    The simulation service creates the rows before it starts the coordinator.
    The coordinator records the report run's status and results, and each
    worker it starts claims and records its own simulation run. A report
    comparing a simulation with itself names that simulation's one run on
    both sides (``names_one_simulation_run``).
    """

    report_run_id: UUID
    baseline_simulation_run_id: UUID
    reform_simulation_run_id: UUID

    @model_validator(mode="after")
    def validate_distinct_runs(self) -> ReportRunIds:
        """Require the report run to be another row than its simulation runs."""
        if self.report_run_id in {
            self.baseline_simulation_run_id,
            self.reform_simulation_run_id,
        }:
            msg = "the report run must differ from its simulation runs"
            raise ValueError(msg)
        return self

    @property
    def names_one_simulation_run(self) -> bool:
        """Whether the baseline and the reform are the same simulation run."""
        return self.baseline_simulation_run_id == self.reform_simulation_run_id

    def simulation_run_id(self, role: SimulationRole) -> UUID:
        """Return the simulation run of ``role``; a standalone role has none."""
        if role is SimulationRole.BASELINE:
            return self.baseline_simulation_run_id
        if role is SimulationRole.REFORM:
            return self.reform_simulation_run_id
        msg = "a standalone simulation has no simulation run in a report run"
        raise ValueError(msg)


class Stage12InvocationContext(StrictContractModel):
    """Deployment and retention context for one call to a coordinator or worker.

    Records the originating request, the environments, the worker version and
    callable, the manifest digests and the artifact prefix. Files written
    under the prefix are kept for at most 30 days after ``created_at``.

    The call works on the Public API's run tables: a report coordinator's call
    names its report run and both simulation runs in ``report_run``, a
    simulation worker's call names the one simulation run it claims in
    ``simulation_run_id``, and a simulation worker's call that calculates a
    run's cliff gap and share names the cliff result it claims in
    ``cliff_result_id``. Its simulation output files go to their own bucket,
    which keeps them.
    """

    contract_version: Literal[1] = 1
    request_id: ContractText
    # The logical environment labels durable records and artifact paths.
    environment: ContractText
    # Modal uses ``main`` for production, so it cannot be inferred from the
    # logical ``production`` label.
    modal_environment: ContractText
    worker_version: ContractText
    modal_application: ContractText
    simulation_callable: ContractText
    version_manifest_sha256: Sha256Digest
    bundle_manifest_sha256: Sha256Digest
    artifact_prefix: Annotated[str, Field(min_length=1, max_length=2048)]
    # Named API v1's Modal call for the comparison of API v1 results, which
    # E7 · 1 deleted. Nothing reads it; E7 · 4 deletes it. Left out of the
    # JSON when unset, so workers that no longer know it accept the call.
    production_function_call_id: ContractText | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    created_at: datetime
    retention_expires_at: datetime
    # A call names one of these three; the coordinator and the workers
    # refuse a call that names none.
    report_run: ReportRunIds | None = None
    simulation_run_id: UUID | None = None
    # Left out of the JSON when unset: a worker deployed before the field
    # refuses it, even as null, so every other call keeps its JSON.
    cliff_result_id: UUID | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    @model_validator(mode="after")
    def validate_retention(self) -> Stage12InvocationContext:
        """Require aware timestamps and a retention window of at most 30 days."""
        _validate_retention(self.created_at, self.retention_expires_at)
        return self

    @model_validator(mode="after")
    def validate_report_run_is_direct(self) -> Stage12InvocationContext:
        """Reject a call naming both a run and an API v1 Modal call.

        A call names at most one of a report run, for its coordinator, a
        simulation run, for a worker, and a cliff result, for a worker
        calculating a run's cliffs.
        """
        if self.records_runs and self.production_function_call_id:
            msg = "a run compared with a production function call has no report run"
            raise ValueError(msg)
        if len(self._named_records()) > 1:
            msg = (
                "a call names one of a report run, a simulation run and a "
                "cliff result, not two"
            )
            raise ValueError(msg)
        return self

    @property
    def records_runs(self) -> bool:
        """Whether the call names a report run, a simulation run or a cliff result."""
        return bool(self._named_records())

    def _named_records(self) -> tuple[object, ...]:
        """Return the report run, simulation run and cliff result the call names."""
        return tuple(
            record
            for record in (
                self.report_run,
                self.simulation_run_id,
                self.cliff_result_id,
            )
            if record is not None
        )


ErrorCode = Annotated[str, Field(min_length=1, max_length=64)]
ErrorSummary = Annotated[str, Field(min_length=1, max_length=512)]
MAX_COMPARISON_RUN_ARTIFACT_RETENTION = timedelta(days=30)


def _validate_retention(created_at: datetime, retention_expires_at: datetime) -> None:
    if created_at.tzinfo is None or retention_expires_at.tzinfo is None:
        msg = "retention timestamps must include a timezone"
        raise ValueError(msg)
    retention = retention_expires_at - created_at
    if retention <= timedelta(0):
        msg = "retention must be greater than zero"
        raise ValueError(msg)
    if retention > MAX_COMPARISON_RUN_ARTIFACT_RETENTION:
        msg = "retention must not exceed 30 days"
        raise ValueError(msg)
