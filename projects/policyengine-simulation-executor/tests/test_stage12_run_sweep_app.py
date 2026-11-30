"""Declaration tests for the Modal app that runs the stuck-run sweep on a schedule."""

from __future__ import annotations

import importlib
import sys
from pathlib import Path
from types import SimpleNamespace

import yaml
from fixtures.fake_modal import install_fake_modal
from policyengine_simulation_contract.stage12_manifest import V2_VERSION_MANIFEST_NAME
from policyengine_simulation_executor.stage12_runtime import (
    inline_household_jobs,
    run_sweep,
)
from policyengine_simulation_executor.stage12_runtime import (
    report_run_access as report_run_access_module,
)

REUSABLE_DEPLOY_WORKFLOW = (
    Path(__file__).resolve().parents[3]
    / ".github"
    / "workflows"
    / "simulation-deploy.reusable.yml"
)


def _load(monkeypatch):
    install_fake_modal(monkeypatch)
    sys.modules.pop("src.modal.run_sweep_app", None)
    return importlib.import_module("src.modal.run_sweep_app")


def _sweep_deploy_steps(job: dict) -> list[dict]:
    return [
        step
        for step in job.get("steps", [])
        if "modal deploy" in step.get("run", "")
        and "src/modal/run_sweep_app.py" in step.get("run", "")
    ]


def _inline_job_deletion_steps(job: dict) -> list[dict]:
    return [
        step
        for step in job.get("steps", [])
        if "src/modal/run_sweep_app.py::delete_replaced_inline_household_jobs"
        in step.get("run", "")
    ]


def test_the_sweep_deploys_with_the_stage12_default_after_every_check() -> None:
    """The unversioned sweep deploys only once the release has passed its checks.

    It deploys in the job that moves the Stage 12 v2 default, which runs after
    the integration and authenticated tests and the Cloud Run promotion, and
    only from ``main``: a dispatch from another branch, which may be behind
    ``main``, leaves the environment's sweep as it is. A failed sweep deploy
    fails that job, whose last step then puts the previous default back.
    """
    workflow = yaml.safe_load(REUSABLE_DEPLOY_WORKFLOW.read_text(encoding="utf-8"))
    jobs = workflow["jobs"]
    publish_job = jobs["publish_stage12_v2_default"]
    step_names = [step.get("name") for step in publish_job["steps"]]
    (sweep_step,) = _sweep_deploy_steps(publish_job)

    assert all(
        not _sweep_deploy_steps(job)
        for name, job in jobs.items()
        if name != "publish_stage12_v2_default"
    )
    assert {"integration", "authenticated_test", "promote_entrypoint"} <= set(
        publish_job["needs"]
    )
    assert sweep_step["run"] == (
        'uv run --frozen modal deploy --env="${{ inputs.modal_environment }}" '
        "src/modal/run_sweep_app.py"
    )
    assert (
        sweep_step["working-directory"] == "projects/policyengine-simulation-executor"
    )
    # Only Modal's tokens: the database URL reaches the scheduled function from
    # its Modal secret, which must exist before this step can deploy it.
    assert sweep_step["env"] == {
        "MODAL_TOKEN_ID": "${{ secrets.MODAL_TOKEN_ID }}",
        "MODAL_TOKEN_SECRET": "${{ secrets.MODAL_TOKEN_SECRET }}",
    }
    # Only from main. With no status function in it, the condition also
    # requires every earlier step to have passed (an implicit success()).
    assert sweep_step["if"] == "${{ github.ref == 'refs/heads/main' }}"
    sweep_position = step_names.index(sweep_step["name"])
    assert sweep_position > step_names.index("Verify a reader resolves the v2 default")
    assert sweep_position < step_names.index(
        "Put the v2 default back after a failed or cancelled step"
    )


def test_the_sweep_runs_every_ten_minutes_with_the_worker_database_secret(
    monkeypatch,
) -> None:
    module = _load(monkeypatch)
    functions = dict(module.app.function_calls)
    options = functions["sweep_stuck_runs"]

    assert module.app.name == "policyengine-simulation-run-sweep"
    assert set(functions) == {
        "sweep_stuck_runs",
        "delete_replaced_inline_household_jobs",
    }
    assert options["schedule"] == {"schedule": "*/10 * * * *"}
    assert options["secrets"] == [
        {
            "args": ("policyengine-modal-worker-database",),
            "kwargs": {"required_keys": ["MODAL_WORKER_DATABASE_URL"]},
        }
    ]
    # One sweep at a time in this app; two at once would still be safe.
    assert options["max_containers"] == 1
    assert options["retries"] == 0
    assert options["image"] is module.sweep_image


def test_the_sweep_image_installs_the_locked_group_and_the_runtime_sources(
    monkeypatch,
) -> None:
    module = _load(monkeypatch)
    calls = {call[0]: call[1:] for call in module.sweep_image.calls}

    assert calls["uv_sync"][1]["frozen"] is True
    assert calls["uv_sync"][1]["extra_options"] == "--only-group modal-simulation-image"
    # The app module imports src.modal at module level, in the container too.
    assert calls["add_local_python_source"][0] == (
        "src.modal",
        "policyengine_simulation_executor",
        "policyengine_simulation_observability",
        "policyengine_simulation_contract",
        "policyengine_simulation_persistence",
        "policyengine_stage12_persistence",
    )


def test_the_scheduled_function_sweeps_with_the_report_run_store(monkeypatch) -> None:
    module = _load(monkeypatch)
    store, window_store = object(), object()
    swept = []
    monkeypatch.setattr(report_run_access_module, "report_run_store", lambda: store)
    monkeypatch.setattr(
        report_run_access_module, "budget_window_store", lambda: window_store
    )

    def recording_sweep(received_store, *, windows):
        swept.append((received_store, windows))
        return run_sweep.SweepSummary(
            checked=3,
            failed=1,
            running=1,
            unknown=1,
            left=0,
            failed_for_age=2,
            failed_without_call=4,
            windows_failed=5,
            windows_succeeded=6,
        )

    monkeypatch.setattr(run_sweep, "sweep_stuck_runs", recording_sweep)

    assert module.sweep_stuck_runs() == {
        "checked": 3,
        "failed": 1,
        "running": 1,
        "unknown": 1,
        "left": 0,
        "failed_for_age": 2,
        "failed_without_call": 4,
        "windows_failed": 5,
        "windows_succeeded": 6,
    }
    assert swept == [(store, window_store)]


def test_replaced_inline_household_jobs_are_deleted_once_the_default_moved() -> None:
    """Each deploy from main deletes them after the new default is verified.

    The household function that now receives calculations is the default's,
    so the jobs of other versions can go. It runs once, with ``modal run``,
    after the sweep deploys and before the step that puts the previous
    default back, which a failed deletion runs, as a failed sweep deploy does.
    """
    workflow = yaml.safe_load(REUSABLE_DEPLOY_WORKFLOW.read_text(encoding="utf-8"))
    jobs = workflow["jobs"]
    publish_job = jobs["publish_stage12_v2_default"]
    step_names = [step.get("name") for step in publish_job["steps"]]
    (deletion_step,) = _inline_job_deletion_steps(publish_job)
    (sweep_step,) = _sweep_deploy_steps(publish_job)

    assert all(
        not _inline_job_deletion_steps(job)
        for name, job in jobs.items()
        if name != "publish_stage12_v2_default"
    )
    assert deletion_step["run"] == (
        'uv run --frozen modal run --env="${{ inputs.modal_environment }}" '
        "src/modal/run_sweep_app.py::delete_replaced_inline_household_jobs"
    )
    assert (
        deletion_step["working-directory"]
        == "projects/policyengine-simulation-executor"
    )
    # Only Modal's tokens: the database URL reaches the function from its
    # Modal secret, and the function reads the manifest in its environment.
    assert deletion_step["env"] == {
        "MODAL_TOKEN_ID": "${{ secrets.MODAL_TOKEN_ID }}",
        "MODAL_TOKEN_SECRET": "${{ secrets.MODAL_TOKEN_SECRET }}",
    }
    assert deletion_step["if"] == "${{ github.ref == 'refs/heads/main' }}"
    deletion_position = step_names.index(deletion_step["name"])
    assert deletion_position > step_names.index(
        "Verify a reader resolves the v2 default"
    )
    assert deletion_position > step_names.index(sweep_step["name"])
    assert deletion_position < step_names.index(
        "Put the v2 default back after a failed or cancelled step"
    )


def test_the_deletion_runs_once_with_the_worker_database_secret(monkeypatch) -> None:
    module = _load(monkeypatch)
    options = dict(module.app.function_calls)["delete_replaced_inline_household_jobs"]

    assert "schedule" not in options
    assert options["secrets"] == [
        {
            "args": ("policyengine-modal-worker-database",),
            "kwargs": {"required_keys": ["MODAL_WORKER_DATABASE_URL"]},
        }
    ]
    assert options["retries"] == 0
    assert options["max_containers"] == 1
    assert options["image"] is module.sweep_image


def test_the_deletion_reads_the_v2_manifest_and_deletes(monkeypatch) -> None:
    module = _load(monkeypatch)
    job_store, manifest_store = object(), object()
    named = []
    deleted_with = []

    def from_name(name, **options):
        named.append((name, options))
        return manifest_store

    def recording_deletion(received_job_store, received_manifest_store):
        deleted_with.append((received_job_store, received_manifest_store))
        return 4

    monkeypatch.setattr(
        sys.modules["modal"],
        "Dict",
        SimpleNamespace(from_name=from_name),
        raising=False,
    )
    monkeypatch.setattr(
        report_run_access_module, "inline_household_job_store", lambda: job_store
    )
    monkeypatch.setattr(
        inline_household_jobs,
        "delete_inline_household_jobs_of_replaced_versions",
        recording_deletion,
    )

    assert module.delete_replaced_inline_household_jobs() == {"deleted": 4}
    assert named == [(V2_VERSION_MANIFEST_NAME, {"create_if_missing": False})]
    assert deleted_with == [(job_store, manifest_store)]
