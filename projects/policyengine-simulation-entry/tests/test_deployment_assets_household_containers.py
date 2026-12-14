"""Deployment wiring for the containers the v2 household functions keep running.

Each deploy gives ``modal deploy`` of the v2 app its environment's minimum
container count and idle window for the household functions: production
keeps one container per country, with extra containers stopped after ten
idle minutes; staging keeps none, with Modal's 60 seconds. Every .py
version's v2 app stays deployed, so once the v2 default has moved, a job of
its own sets the default's household functions to the environment's minimum
again and every other v2 app's to 0.
"""

from __future__ import annotations

import pytest
import yaml
from test_deployment_assets_support import (
    REUSABLE_DEPLOY_WORKFLOW,
    WORKFLOWS_DIRECTORY,
    evaluate_github_expression,
    step_shell,
    workflow_jobs,
)

MIN_CONTAINERS_INPUT = "household_function_min_containers"
SCALEDOWN_WINDOW_INPUT = "household_function_scaledown_window_seconds"
V2_DEPLOY_STEP = "Deploy the additional versioned v2 Modal application"
DEFAULT_JOB = "publish_stage12_v2_default"
LOWERING_JOB = "lower_replaced_household_containers"
LOWERING_STEP = "Keep household containers running only in two versions' v2 apps"
LOWERING_MODULE = "src.modal.utils.lower_replaced_household_containers"
EXECUTOR_DIRECTORY = "projects/policyengine-simulation-executor"


def _jobs() -> dict:
    return workflow_jobs(REUSABLE_DEPLOY_WORKFLOW)


def _step(job: dict, name: str) -> dict:
    matching = [step for step in job["steps"] if step.get("name") == name]
    assert len(matching) == 1, name
    return matching[0]


def _lowering_job() -> dict:
    jobs = _jobs()
    assert LOWERING_JOB in jobs
    return jobs[LOWERING_JOB]


def _reusable_inputs() -> dict:
    workflow = yaml.safe_load(REUSABLE_DEPLOY_WORKFLOW.read_text(encoding="utf-8"))
    # PyYAML reads the ``on`` key as True.
    return workflow[True]["workflow_call"]["inputs"]


def _reusable_deploy_calls() -> dict[tuple[str, str], dict]:
    """Return each job that calls the reusable deploy, by workflow file and job."""
    calls = {}
    for path in sorted(WORKFLOWS_DIRECTORY.glob("*.yml")):
        jobs = yaml.safe_load(path.read_text(encoding="utf-8")).get("jobs") or {}
        for job_id, job in jobs.items():
            if job.get("uses") == "./.github/workflows/simulation-deploy.reusable.yml":
                calls[(path.name, job_id)] = job
    return calls


@pytest.mark.parametrize("input_name", [MIN_CONTAINERS_INPUT, SCALEDOWN_WINDOW_INPUT])
def test_the_reusable_deploy_requires_both_household_settings(input_name):
    inputs = _reusable_inputs()

    assert input_name in inputs
    assert inputs[input_name]["required"] is True
    assert inputs[input_name]["type"] == "number"
    assert "default" not in inputs[input_name]


@pytest.mark.parametrize(
    ("workflow", "job_id", "modal_environment", "minimum", "window"),
    [
        ("simulation-deploy.yml", "beta", "staging", 0, 60),
        ("simulation-deploy.yml", "prod", "main", 1, 600),
        ("stage12-deploy.yml", "deploy-stage12-staging", "staging", 0, 60),
        ("stage12-deploy.yml", "deploy-stage12-production", "main", 1, 600),
    ],
)
def test_each_deploy_sets_its_environments_household_settings(
    workflow, job_id, modal_environment, minimum, window
):
    settings = _reusable_deploy_calls()[(workflow, job_id)]["with"]

    assert settings["modal_environment"] == modal_environment
    assert settings.get(MIN_CONTAINERS_INPUT) == minimum
    assert settings.get(SCALEDOWN_WINDOW_INPUT) == window


def test_every_call_of_the_reusable_deploy_is_covered():
    """A new caller must be added to the table above with its own values."""
    assert set(_reusable_deploy_calls()) == {
        ("simulation-deploy.yml", "beta"),
        ("simulation-deploy.yml", "prod"),
        ("stage12-deploy.yml", "deploy-stage12-staging"),
        ("stage12-deploy.yml", "deploy-stage12-production"),
    }


def test_the_v2_deploy_passes_the_settings_to_modal_deploy():
    deploy = _step(_jobs()["deploy_stage12_v2"], V2_DEPLOY_STEP)

    assert "modal deploy" in deploy["run"]
    assert "src/modal/v2_app.py" in deploy["run"]
    assert deploy["env"].get("HOUSEHOLD_FUNCTION_MIN_CONTAINERS") == (
        f"${{{{ inputs.{MIN_CONTAINERS_INPUT} }}}}"
    )
    assert deploy["env"].get("HOUSEHOLD_FUNCTION_SCALEDOWN_WINDOW_SECONDS") == (
        f"${{{{ inputs.{SCALEDOWN_WINDOW_INPUT} }}}}"
    )


def test_the_settings_reach_no_other_step():
    for job_id, job in _jobs().items():
        for step in job.get("steps", []):
            if step.get("name") == V2_DEPLOY_STEP:
                continue
            environment = step.get("env") or {}
            assert "HOUSEHOLD_FUNCTION_MIN_CONTAINERS" not in environment, job_id
            assert "HOUSEHOLD_FUNCTION_SCALEDOWN_WINDOW_SECONDS" not in environment, (
                job_id
            )


def test_the_lowering_job_waits_for_the_default_move():
    job = _lowering_job()

    assert job["name"] == LOWERING_STEP
    assert job["needs"] == [DEFAULT_JOB]
    assert job["environment"] == "${{ inputs.release_environment }}"
    assert job["runs-on"] == "ubuntu-latest"
    assert job["defaults"]["run"]["shell"] == "bash"


def _context(*, default_result="success", deploy_stage12=True, cancelled=False):
    return {
        "inputs": {"deploy_stage12_v2": deploy_stage12},
        "needs": {DEFAULT_JOB: {"result": default_result}},
        "cancelled": cancelled,
    }


@pytest.mark.parametrize(
    ("context", "runs"),
    [
        (_context(), True),
        (_context(default_result="failure"), False),
        (_context(default_result="skipped"), False),
        (_context(default_result="cancelled"), False),
        (_context(deploy_stage12=False), False),
        (_context(deploy_stage12=False, default_result="skipped"), False),
        (_context(cancelled=True), False),
    ],
    ids=[
        "default-moved",
        "default-job-failed",
        "default-job-skipped",
        "default-job-cancelled",
        "stage12-input-off",
        "stage12-not-requested",
        "run-cancelled",
    ],
)
def test_the_lowering_job_runs_only_after_a_successful_default_move(context, runs):
    job = _lowering_job()

    assert bool(evaluate_github_expression(job["if"], context, job_if=True)) is runs


def test_the_lowering_step_runs_the_script_in_the_deploys_modal_environment():
    job = _lowering_job()
    step = _step(job, LOWERING_STEP)

    # The default's functions get the minimum the deploy gave the v2 app.
    assert step["run"] == (
        f"uv run --frozen python -m {LOWERING_MODULE} "
        '--environment "${{ inputs.modal_environment }}" '
        "--manifest-name simulation-api-v2-version-manifest "
        f'--default-min-containers "${{{{ inputs.{MIN_CONTAINERS_INPUT} }}}}"'
    )
    assert step["working-directory"] == EXECUTOR_DIRECTORY
    # Only Modal's tokens: the script reads the manifest and changes the
    # functions in the Modal environment it is given.
    assert step["env"] == {
        "MODAL_TOKEN_ID": "${{ secrets.MODAL_TOKEN_ID }}",
        "MODAL_TOKEN_SECRET": "${{ secrets.MODAL_TOKEN_SECRET }}",
    }
    assert "if" not in step
    assert "continue-on-error" not in step
    assert "continue-on-error" not in job


def test_the_lowering_job_installs_the_executors_locked_dependencies_first():
    job = _lowering_job()
    names = [step.get("name") for step in job["steps"]]
    install = _step(job, "Install the household container script's dependencies")

    assert install["run"] == "uv sync --frozen"
    assert install["working-directory"] == EXECUTOR_DIRECTORY
    assert names.index(install["name"]) < names.index(LOWERING_STEP)
    setup_uv = next(
        step
        for step in job["steps"]
        if str(step.get("uses", "")).startswith("astral-sh/setup-uv@")
    )
    assert setup_uv["with"]["version"] == "0.13.6"
    assert job["steps"][-1]["name"] == LOWERING_STEP


def test_only_the_lowering_job_runs_the_script():
    """A failed lowering never puts the previous v2 default back."""
    jobs = _jobs()

    for job_id, job in jobs.items():
        if job_id == LOWERING_JOB:
            continue
        for step in job.get("steps", []):
            assert LOWERING_MODULE not in step_shell(step), job_id
    restore = _step(
        jobs[DEFAULT_JOB], "Put the v2 default back after a failed or cancelled step"
    )
    assert jobs[DEFAULT_JOB]["steps"][-1] is restore
