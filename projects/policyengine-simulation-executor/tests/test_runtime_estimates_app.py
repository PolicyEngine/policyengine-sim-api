"""Declaration tests for the scheduled Modal app that computes runtime estimates."""

from __future__ import annotations

import ast
import importlib
import sys
import tomllib
from pathlib import Path

import pytest
import yaml
from fixtures.fake_modal import install_fake_modal
from packaging.requirements import Requirement
from policyengine_simulation_contract import runtime_estimates_state
from src.modal import runtime_estimate_records
from src.modal.runtime_estimate_statistics import ProductionRun

PROJECT_ROOT = Path(__file__).resolve().parents[1]
REUSABLE_DEPLOY_WORKFLOW = (
    PROJECT_ROOT.parents[1] / ".github" / "workflows" / "simulation-deploy.reusable.yml"
)
APP_MODULE = "src.modal.runtime_estimates_app"
# Imported again with each test's fake modal, which it builds the image with.
IMAGE_MODULE = "src.modal.runtime_estimates_image"
SMOKE_MODULE = "src.modal.runtime_estimates_image_smoke"
APP_PATH = "src/modal/runtime_estimates_app.py"
SERVICE_ACCOUNT_ENV = "RUNTIME_ESTIMATES_GOOGLE_SERVICE_ACCOUNT_EMAIL"
PROVIDER_ENV = "RUNTIME_ESTIMATES_GOOGLE_WORKLOAD_IDENTITY_PROVIDER"
SERVICE_ACCOUNT = (
    "simulation-runtime-estimates@policyengine-observability.iam.gserviceaccount.com"
)
PROVIDER = (
    "projects/123456/locations/global/workloadIdentityPools/"
    "modal-runtime-estimates/providers/modal-runtime-estimates"
)


def _load(monkeypatch):
    """Import the app module as ``modal deploy`` does, with the deploy's variables."""
    install_fake_modal(monkeypatch)
    monkeypatch.setenv(SERVICE_ACCOUNT_ENV, SERVICE_ACCOUNT)
    monkeypatch.setenv(PROVIDER_ENV, PROVIDER)
    for module_name in (APP_MODULE, IMAGE_MODULE):
        sys.modules.pop(module_name, None)
    return importlib.import_module(APP_MODULE)


def _estimates_deploy_steps(job: dict) -> list[dict]:
    return [step for step in job.get("steps", []) if APP_PATH in step.get("run", "")]


def test_the_app_has_the_name_its_identity_binding_admits(monkeypatch) -> None:
    module = _load(monkeypatch)

    assert module.app.name == "policyengine-simulation-runtime-estimates"


def test_the_estimates_run_once_a_day_one_at_a_time_without_a_secret(
    monkeypatch,
) -> None:
    """Google credentials come from Modal's identity token, not a stored secret."""
    module = _load(monkeypatch)
    ((name, options),) = module.app.function_calls

    assert name == "refresh_runtime_estimates"
    assert options["schedule"] == {"schedule": "20 4 * * *"}
    assert options["max_containers"] == 1
    assert "secrets" not in options
    assert options["image"] is module.estimates_image


def test_the_image_bakes_in_the_estimates_account_and_provider(monkeypatch) -> None:
    module = _load(monkeypatch)
    calls = {call[0]: call[1:] for call in module.estimates_image.calls}

    assert calls["env"] == (
        {SERVICE_ACCOUNT_ENV: SERVICE_ACCOUNT, PROVIDER_ENV: PROVIDER},
    )


def test_the_image_turns_off_opentelemetry_which_nothing_receives(monkeypatch) -> None:
    """Without it, starting the observability runtime writes two ERROR records.

    The image installs no OpenTelemetry SDK and names no collector, so traces
    and metrics have nowhere to go. The setting comes before the copied
    sources, so the smoke's image has it too.
    """
    module = _load(monkeypatch)
    layers = [call[0] for call in module.estimates_image.calls]
    environment_layers = [
        call[1] for call in module.estimates_image.calls if call[0] == "env"
    ]

    assert environment_layers[0] == {"OTEL_SDK_DISABLED": "true"}
    assert layers.index("env") < layers.index("add_local_python_source")


@pytest.mark.parametrize("missing_name", [SERVICE_ACCOUNT_ENV, PROVIDER_ENV])
def test_deploying_without_the_estimates_account_or_provider_fails(
    monkeypatch, missing_name
) -> None:
    install_fake_modal(monkeypatch)
    monkeypatch.setenv(SERVICE_ACCOUNT_ENV, SERVICE_ACCOUNT)
    monkeypatch.setenv(PROVIDER_ENV, PROVIDER)
    monkeypatch.setenv(missing_name, " ")
    for module_name in (APP_MODULE, IMAGE_MODULE):
        sys.modules.pop(module_name, None)

    with pytest.raises(RuntimeError, match=missing_name):
        importlib.import_module(APP_MODULE)


def test_the_image_installs_only_the_estimates_group_and_the_sources_it_imports(
    monkeypatch,
) -> None:
    module = _load(monkeypatch)
    calls = {call[0]: call[1:] for call in module.estimates_image.calls}
    project = tomllib.loads((PROJECT_ROOT / "pyproject.toml").read_text("utf-8"))
    group = project["dependency-groups"]["modal-runtime-estimates-image"]

    assert calls["uv_sync"][1] == {
        "frozen": True,
        "extra_options": "--only-group modal-runtime-estimates-image",
        "uv_version": "0.13.6",
    }
    assert {Requirement(requirement).name for requirement in group} >= {
        "google-cloud-bigquery",
        "policyengine-observability",
        "pydantic",
    }
    assert calls["add_local_python_source"] == (
        (
            "src.modal",
            "policyengine_simulation_contract",
            "policyengine_simulation_observability",
        ),
        {"copy": True},
    )


def test_the_scheduled_function_reads_as_the_estimates_account_and_writes_the_dict(
    monkeypatch,
) -> None:
    module = _load(monkeypatch)
    monkeypatch.setenv("OTEL_SDK_DISABLED", "true")
    reads = []

    def recording_read(
        *, workload_identity_provider, service_account_email, window_start, window_end
    ) -> list[ProductionRun]:
        reads.append((workload_identity_provider, service_account_email))
        return [
            ProductionRun(
                country="uk",
                region="uk",
                national_execution=None,
                duration_seconds=70.0,
                queue_seconds=None,
                stage_seconds={},
            )
        ] * 20

    written_tables = []
    monkeypatch.setattr(
        runtime_estimate_records,
        "read_production_runs_with_workload_identity",
        recording_read,
    )
    monkeypatch.setattr(
        runtime_estimates_state, "put_runtime_estimate_table", written_tables.append
    )

    summary = module.refresh_runtime_estimates()

    assert reads == [(PROVIDER, SERVICE_ACCOUNT)]
    (table,) = written_tables
    assert [
        (estimate.country, estimate.region_type) for estimate in table.estimates
    ] == [("uk", None), ("uk", "national")]
    assert summary["estimate_count"] == 2


def test_the_app_deploys_from_main_after_every_check_with_its_variables() -> None:
    """Both callers run this job: beta for Modal staging, prod for Modal main.

    Its own job, so a failed estimates deploy puts back no routing or Stage 12
    default, though in the beta run it skips the production deployment. Only
    from main: a dispatch from another branch, which may be behind main,
    leaves the environment's schedule as it is.
    """
    workflow = yaml.safe_load(REUSABLE_DEPLOY_WORKFLOW.read_text(encoding="utf-8"))
    jobs = workflow["jobs"]
    deploying_jobs = [
        name for name, job in jobs.items() if _estimates_deploy_steps(job)
    ]
    job = jobs["deploy_runtime_estimates"]
    (deploy_step,) = _estimates_deploy_steps(job)

    assert deploying_jobs == ["deploy_runtime_estimates"]
    assert set(job["needs"]) == {
        "integration",
        "authenticated_test",
        "promote_entrypoint",
    }
    assert " ".join(job["if"].split()) == (
        "${{ !cancelled() && github.ref == 'refs/heads/main' && "
        "needs.integration.result == 'success' && "
        "needs.authenticated_test.result == 'success' && "
        "(!inputs.promote_entrypoint || "
        "needs.promote_entrypoint.result == 'success') }}"
    )
    assert job["environment"] == "${{ inputs.release_environment }}"
    assert deploy_step["run"] == (
        'uv run --frozen modal deploy --env="${{ inputs.modal_environment }}" '
        f"{APP_PATH}"
    )
    assert deploy_step["working-directory"] == (
        "projects/policyengine-simulation-executor"
    )
    # Not the OBSERVABILITY_* names: the log writer reads those.
    assert deploy_step["env"] == {
        "MODAL_TOKEN_ID": "${{ secrets.MODAL_TOKEN_ID }}",
        "MODAL_TOKEN_SECRET": "${{ secrets.MODAL_TOKEN_SECRET }}",
        SERVICE_ACCOUNT_ENV: f"${{{{ vars.{SERVICE_ACCOUNT_ENV} }}}}",
        PROVIDER_ENV: f"${{{{ vars.{PROVIDER_ENV} }}}}",
    }


def test_the_image_smoke_builds_the_deployed_image_without_its_variables(
    monkeypatch,
) -> None:
    """The smoke has no estimates variables, so it stops before that last layer."""
    module = _load(monkeypatch)
    sys.modules.pop(SMOKE_MODULE, None)
    smoke = importlib.import_module(SMOKE_MODULE)

    assert smoke.app.name == "policyengine-simulation-runtime-estimates-smoke"
    assert module.estimates_image.calls[-1][0] == "env"
    assert smoke.smoke_image.calls == module.estimates_image.calls[:-1]


def _modules_imported_in_functions(path: Path, function_name: str | None) -> set[str]:
    """Return the modules imported inside ``function_name``, or any function."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    functions = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef)
        and (function_name is None or node.name == function_name)
    ]
    imported: set[str] = set()
    for function in functions:
        for node in ast.walk(function):
            if isinstance(node, ast.Import):
                imported.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                for alias in node.names:
                    submodule = f"{node.module}.{alias.name}"
                    try:
                        importlib.import_module(submodule)
                    except ModuleNotFoundError:
                        imported.add(node.module)
                    else:
                        imported.add(submodule)
    return imported


def test_the_image_smoke_imports_what_the_scheduled_function_imports(
    monkeypatch,
) -> None:
    """What the function, and the records module when it reads, import later."""
    _load(monkeypatch)
    monkeypatch.setenv("OTEL_SDK_DISABLED", "true")
    sys.modules.pop(SMOKE_MODULE, None)
    smoke = importlib.import_module(SMOKE_MODULE)
    modal_sources = PROJECT_ROOT / "src" / "modal"
    imported_later = _modules_imported_in_functions(
        modal_sources / "runtime_estimates_app.py", "refresh_runtime_estimates"
    ) | _modules_imported_in_functions(
        modal_sources / "runtime_estimate_records.py", None
    )

    assert imported_later == {
        "google.cloud.bigquery",
        "policyengine_simulation_contract.runtime_estimates_state",
        "policyengine_simulation_observability.observability",
        "src.modal.runtime_estimate_records",
        "src.modal.runtime_estimates_job",
    }
    assert smoke.import_estimates_modules() == sorted(imported_later)
