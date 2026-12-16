"""Unit tests for Modal deployment bash scripts.

These tests verify the bash scripts in .github/scripts/ work correctly.
Tests use subprocess to invoke the scripts and verify their behavior.
"""

import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest
from fixtures.test_modal_scripts import REPO_ROOT, SCRIPTS_DIR

pytest_plugins = ("fixtures.test_modal_scripts",)

FAKE_HF_TOKEN = "hf_test"

INTEGRATION_TEST_AUTH_VARIABLES = (
    "SIMULATION_TEST_AUTH_REQUIRED",
    "SIMULATION_TEST_AUTH_ISSUER",
    "SIMULATION_TEST_AUTH_AUDIENCE",
    "SIMULATION_TEST_AUTH_CLIENT_ID",
    "SIMULATION_TEST_AUTH_CLIENT_SECRET",
)
# The prefix of the variables the integration tests' Settings read.
INTEGRATION_SETTINGS_PREFIX = "simulation_integ_test_"
MINTED_ACCESS_TOKEN = "minted-test-access-token"


def _run_bash(
    *arguments: str,
    env: dict[str, str] | None = None,
    cwd: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run bash on a repository script, capturing text output; a failure is returned."""
    return subprocess.run(
        ["bash", *arguments],
        capture_output=True,
        text=True,
        env=env,
        cwd=cwd,
        check=False,
    )


@dataclass(frozen=True)
class IntegrationScriptRun:
    """One run of simulation-run-integ-tests.sh against fake uv and curl."""

    result: subprocess.CompletedProcess[str]
    # The arguments of each uv call, in order.
    uv_calls: list[str]
    # The integration-test settings the pytest process received.
    pytest_environment: dict[str, str]


def _run_integration_tests_script(
    tmp_path: Path,
    environment: str,
    *,
    extra_environment: dict[str, str] | None = None,
) -> IntegrationScriptRun:
    """Run the script with fake uv and curl first on PATH, from the repository root.

    The fake uv records its arguments and, for ``uv run``, the
    ``simulation_integ_test_*`` variables it received. pytest-xdist workers
    are child processes of that pytest process and inherit its environment.
    The fake curl answers the token request with ``MINTED_ACCESS_TOKEN``.
    """
    uv_calls_log = tmp_path / "uv_calls.log"
    pytest_environment_log = tmp_path / "pytest_environment.log"
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    fake_uv = fake_bin / "uv"
    fake_uv.write_text(
        "#!/bin/bash\n"
        'printf "%s\\n" "$*" >> "$UV_CALLS_LOG"\n'
        'if [ "$1" = "run" ]; then\n'
        f"  env | grep '^{INTEGRATION_SETTINGS_PREFIX}' | sort"
        ' > "$PYTEST_ENVIRONMENT_LOG"\n'
        "fi\n"
    )
    fake_curl = fake_bin / "curl"
    fake_curl.write_text(
        f"#!/bin/bash\nprintf '%s' '{{\"access_token\": \"{MINTED_ACCESS_TOKEN}\"}}'\n"
    )
    for fake_tool in (fake_uv, fake_curl):
        fake_tool.chmod(0o755)

    script_environment = {
        name: value
        for name, value in os.environ.items()
        if name not in INTEGRATION_TEST_AUTH_VARIABLES
        and not name.startswith(INTEGRATION_SETTINGS_PREFIX)
    }
    script_environment["PATH"] = f"{fake_bin}:{script_environment['PATH']}"
    script_environment["UV_CALLS_LOG"] = str(uv_calls_log)
    script_environment["PYTEST_ENVIRONMENT_LOG"] = str(pytest_environment_log)
    script_environment.update(extra_environment or {})

    result = _run_bash(
        str(SCRIPTS_DIR / "simulation-run-integ-tests.sh"),
        environment,
        "https://candidate.example.test",
        "1.690.7",
        "2.88.20",
        env=script_environment,
        cwd=REPO_ROOT,
    )
    uv_calls = uv_calls_log.read_text().splitlines() if uv_calls_log.exists() else []
    pytest_environment: dict[str, str] = {}
    if pytest_environment_log.exists():
        for setting in pytest_environment_log.read_text().splitlines():
            name, _, value = setting.partition("=")
            pytest_environment[name] = value
    return IntegrationScriptRun(result, uv_calls, pytest_environment)


class TestModalExtractVersions:
    """Tests for modal-extract-versions.sh."""

    script = SCRIPTS_DIR / "modal-extract-versions.sh"

    def test_script_exists(self):
        """Script file should exist."""
        assert self.script.exists(), f"Script not found at {self.script}"

    def test_script_is_executable_or_can_be_run_with_bash(self):
        """Script should be runnable with bash."""
        result = _run_bash("-n", str(self.script))
        assert result.returncode == 0, f"Syntax error in script: {result.stderr}"

    def test_extracts_versions_from_policyengine_bundle(self, temp_github_output):
        """Should extract model and data versions from policyengine.py's bundle."""
        project_dir = REPO_ROOT / "projects" / "policyengine-simulation-executor"

        if not (project_dir / "uv.lock").exists():
            pytest.skip("uv.lock not found in project directory")

        env = os.environ.copy()
        env["GITHUB_OUTPUT"] = temp_github_output

        result = _run_bash(str(self.script), str(project_dir), env=env)

        assert result.returncode == 0, f"Script failed: {result.stderr}"

        with Path(temp_github_output).open() as f:
            output = f.read()

        assert "policyengine_version=" in output
        assert "policyengine_core_version=" in output
        assert "us_version=" in output
        assert "us_data_version=" in output
        assert "uk_version=" in output
        assert "uk_data_version=" in output

    def test_deploy_workflow_passes_core_version_to_modal(self):
        """Deploy workflow should pass core version into the Modal app build."""
        workflow = (
            REPO_ROOT / ".github" / "workflows" / "simulation-deploy.reusable.yml"
        ).read_text(encoding="utf-8")

        assert "policyengine_core_version" in workflow
        assert (
            "POLICYENGINE_CORE_VERSION: "
            "${{ needs.prepare.outputs.policyengine_core_version }}" in workflow
        )

    def test_deploy_workflow_threads_force_latest_to_routing_publisher(self):
        """The manual rollback flag reaches the job that moves latest."""
        deploy_workflow = (
            REPO_ROOT / ".github" / "workflows" / "simulation-deploy.yml"
        ).read_text(encoding="utf-8")
        reusable_workflow = (
            REPO_ROOT / ".github" / "workflows" / "simulation-deploy.reusable.yml"
        ).read_text(encoding="utf-8")

        assert "force_latest:" in deploy_workflow
        assert "force_latest: ${{ inputs.force_latest || false }}" in deploy_workflow
        assert "force_latest:" in reusable_workflow
        # The latest job's plan step passes the input to
        # routing-plan-latest.sh, which adds --force-latest when it is true;
        # the routes plan never moves latest, so routing-plan.sh takes no
        # such option. test_routing_and_sentinel_scripts.py in the
        # entrypoint project runs both scripts.
        assert "FORCE_LATEST: ${{ inputs.force_latest }}" in reusable_workflow
        assert "run: ../../.github/scripts/routing-plan-latest.sh" in reusable_workflow
        assert "args+=(--force-latest)" in (
            SCRIPTS_DIR / "routing-plan-latest.sh"
        ).read_text(encoding="utf-8")
        assert "--force-latest" not in (SCRIPTS_DIR / "routing-plan.sh").read_text(
            encoding="utf-8"
        )
        assert (
            reusable_workflow.index("deploy_executor:")
            < reusable_workflow.index("update_routing:")
            < reusable_workflow.index("publish_latest:")
        )


class TestModalHealthCheck:
    """Tests for modal-health-check.sh."""

    script = SCRIPTS_DIR / "modal-health-check.sh"

    def test_script_exists(self):
        """Script file should exist."""
        assert self.script.exists(), f"Script not found at {self.script}"

    def test_script_syntax(self):
        """Script should have valid bash syntax."""
        result = _run_bash("-n", str(self.script))
        assert result.returncode == 0, f"Syntax error: {result.stderr}"

    def test_requires_base_url_argument(self):
        """Should fail when no URL is provided."""
        result = _run_bash(str(self.script))
        assert result.returncode != 0, "Should fail without URL argument"

    def test_fails_on_unreachable_url(self):
        """Should fail when URL is unreachable."""
        result = _run_bash(
            str(self.script), "http://localhost:99999/nonexistent", "1", "1"
        )
        assert result.returncode != 0, "Should fail on unreachable URL"


class TestModalImageSmoke:
    """Tests for modal-image-smoke.sh."""

    script = SCRIPTS_DIR / "modal-image-smoke.sh"

    def test_requires_hf_token_before_running_modal(self, tmp_path):
        """Image validation must not depend on stale Modal secret contents."""
        uv_calls_log = tmp_path / "uv_calls.log"
        fake_bin = tmp_path / "bin"
        fake_bin.mkdir()
        fake_uv = fake_bin / "uv"
        fake_uv.write_text('#!/bin/bash\nprintf "%s\\n" "$*" >> "$UV_CALLS_LOG"\n')
        fake_uv.chmod(0o755)

        env = os.environ.copy()
        env.update(
            {
                "PATH": f"{fake_bin}:{env['PATH']}",
                "UV_CALLS_LOG": str(uv_calls_log),
            }
        )
        env.pop("PE_UK_PRIVATE_HF_READ_TOKEN", None)

        result = _run_bash(str(self.script), "staging", env=env)

        assert result.returncode != 0
        assert "PE_UK_PRIVATE_HF_READ_TOKEN is required" in result.stderr
        assert not uv_calls_log.exists()

    def test_syncs_expected_hf_key_before_image_smokes(self, tmp_path):
        """The image check must rename the GitHub token for Modal consumers."""
        uv_calls_log = tmp_path / "uv_calls.log"
        fake_bin = tmp_path / "bin"
        fake_bin.mkdir()
        fake_uv = fake_bin / "uv"
        fake_uv.write_text('#!/bin/bash\nprintf "%s\\n" "$*" >> "$UV_CALLS_LOG"\n')
        fake_uv.chmod(0o755)

        env = os.environ.copy()
        env.update(
            {
                "PATH": f"{fake_bin}:{env['PATH']}",
                "UV_CALLS_LOG": str(uv_calls_log),
                "PE_UK_PRIVATE_HF_READ_TOKEN": FAKE_HF_TOKEN,
            }
        )

        result = _run_bash(str(self.script), "staging", env=env)

        assert result.returncode == 0, result.stderr
        calls = uv_calls_log.read_text(encoding="utf-8").splitlines()
        assert calls[0] == (
            "run --frozen modal secret create pe-uk-private-hf-read-token "
            f"HUGGING_FACE_TOKEN={FAKE_HF_TOKEN} --env=staging --force"
        )
        assert calls[1:] == [
            "run --frozen modal run --env=staging "
            "src/policyengine_simulation_gateway/smoke_app.py",
            "run --frozen modal run --env=staging src/modal/smoke_app.py",
            "run --frozen modal run --env=staging "
            "src/modal/v2_static_runtime_files_smoke.py",
            # Builds every v2 image and imports its entry points.
            "run --frozen modal run --env=staging src/modal/v2_image_smoke.py",
            # The scheduled runtime estimates app's own image.
            "run --frozen modal run --env=staging "
            "src/modal/runtime_estimates_image_smoke.py",
        ]

    def test_workflow_supplies_hf_token(self):
        """CI must validate the GitHub value before synchronizing it to Modal."""
        workflow = (
            REPO_ROOT / ".github" / "workflows" / "pr-image-smoke.yml"
        ).read_text(encoding="utf-8")

        assert (
            "PE_UK_PRIVATE_HF_READ_TOKEN: "
            "${{ secrets.PE_UK_PRIVATE_HF_READ_TOKEN }}" in workflow
        )
        assert (
            "HUGGING_FACE_TOKEN: ${{ secrets.PE_UK_PRIVATE_HF_READ_TOKEN }}" in workflow
        )
        assert "python -m src.modal.utils.validate_hf_access" in workflow
        assert workflow.index("Validate the GitHub UK private-data credential") < (
            workflow.index("Run image smokes")
        )

    def test_workflow_runs_when_a_library_the_v2_images_copy_changes(self):
        """A change to a library the v2 images copy builds and imports them again.

        The Stage 12 library's stores use the simulation service library's
        table models, so the images copy both.
        """
        workflow = (
            REPO_ROOT / ".github" / "workflows" / "pr-image-smoke.yml"
        ).read_text(encoding="utf-8")

        for library in (
            "policyengine-simulation-contract",
            "policyengine-simulation-observability",
            "policyengine-simulation-persistence",
            "policyengine-stage12-persistence",
        ):
            assert f"- 'libs/{library}/**'" in workflow, library

    def test_deployment_sources_exclude_legacy_hf_secret_names(self):
        paths = (
            REPO_ROOT / ".github/scripts/modal-image-smoke.sh",
            REPO_ROOT / ".github/scripts/modal-sync-secrets.sh",
            REPO_ROOT / ".github/workflows/pr-image-smoke.yml",
            REPO_ROOT / ".github/workflows/simulation-deploy.reusable.yml",
            REPO_ROOT / "projects/policyengine-simulation-executor/src/modal/app.py",
            REPO_ROOT / "projects/policyengine-simulation-executor/src/modal/v2_app.py",
            REPO_ROOT
            / "projects/policyengine-simulation-executor/src/modal/v2_images.py",
            REPO_ROOT
            / "projects/policyengine-simulation-executor/src/modal/precompute_app.py",
            REPO_ROOT
            / "projects/policyengine-simulation-executor/src/modal"
            / "stage12_precompute_app.py",
        )
        sources = "\n".join(path.read_text(encoding="utf-8") for path in paths)

        assert "secrets.HF_TOKEN" not in sources
        assert "huggingface-token" not in sources
        assert "policyengine-data-credentials" not in sources
        assert "PE_UK_PRIVATE_HF_READ_TOKEN" in sources
        assert "pe-uk-private-hf-read-token" in sources

    def test_deployment_validates_before_syncing_the_exact_value(self):
        """Deployment must validate the source value before synchronizing it."""
        workflow = (
            REPO_ROOT / ".github" / "workflows" / "simulation-deploy.reusable.yml"
        ).read_text(encoding="utf-8")

        local_validation = "Validate the GitHub UK private-data credential"
        sync = "Synchronize the Modal UK private-data credential"
        validation_command = "python -m src.modal.utils.validate_hf_access"
        assert workflow.index(local_validation) < workflow.index(sync)
        assert (
            "HUGGING_FACE_TOKEN: ${{ secrets.PE_UK_PRIVATE_HF_READ_TOKEN }}" in workflow
        )
        assert workflow.count(validation_command) == 1
        assert '"HUGGING_FACE_TOKEN=${PE_UK_PRIVATE_HF_READ_TOKEN}"' in workflow
        sync_section = workflow[
            workflow.index(sync) : workflow.index("Synchronize Modal runtime secrets")
        ]
        assert (
            "if: ${{ inputs.deploy_existing_stack || inputs.deploy_stage12_v2 }}"
            in sync_section
        )


class TestSimulationDeploymentSummary:
    """Tests for simulation-deployment-summary.sh."""

    script = SCRIPTS_DIR / "simulation-deployment-summary.sh"

    def test_script_exists(self):
        """Script file should exist."""
        assert self.script.exists(), f"Script not found at {self.script}"

    def test_script_syntax(self):
        """Script should have valid bash syntax."""
        result = _run_bash("-n", str(self.script))
        assert result.returncode == 0, f"Syntax error: {result.stderr}"

    def test_generates_success_summary(self, temp_github_step_summary):
        """Should generate markdown summary for successful deployments."""
        env = os.environ.copy()
        env["GITHUB_STEP_SUMMARY"] = temp_github_step_summary

        result = _run_bash(
            str(self.script),
            "success",
            "https://beta.example.com",
            "success",
            "https://prod.example.com",
            env=env,
        )

        assert result.returncode == 0, f"Script failed: {result.stderr}"

        with Path(temp_github_step_summary).open() as f:
            summary = f.read()

        assert "Simulation API Deployment Summary" in summary
        assert "Beta deployment" in summary
        assert "Prod deployment" in summary
        assert "Candidate URL: https://beta.example.com" in summary
        assert "Stable URL: https://prod.example.com" in summary
        assert "https://beta.example.com" in summary
        assert "https://prod.example.com" in summary

    def test_generates_skipped_summary(self, temp_github_step_summary):
        """Should handle skipped deployments."""
        env = os.environ.copy()
        env["GITHUB_STEP_SUMMARY"] = temp_github_step_summary

        result = _run_bash(
            str(self.script),
            "skipped",
            "",
            "success",
            "https://prod.example.com",
            env=env,
        )

        assert result.returncode == 0

        with Path(temp_github_step_summary).open() as f:
            summary = f.read()

        assert "Beta deployment" in summary


class TestModalSyncSecrets:
    """Tests for modal-sync-secrets.sh."""

    script = SCRIPTS_DIR / "modal-sync-secrets.sh"

    def test_script_exists(self):
        """Script file should exist."""
        assert self.script.exists(), f"Script not found at {self.script}"

    def test_script_syntax(self):
        """Script should have valid bash syntax."""
        result = _run_bash("-n", str(self.script))
        assert result.returncode == 0, f"Syntax error: {result.stderr}"

    def test_requires_modal_environment_argument(self):
        """Should fail when no modal environment is provided."""
        result = _run_bash(str(self.script))
        assert result.returncode != 0, "Should fail without modal environment"

    def test_fails_when_gateway_auth_config_is_partial(self):
        """Should fail before touching Modal when auth config is partial."""
        env = os.environ.copy()
        env["PE_UK_PRIVATE_HF_READ_TOKEN"] = FAKE_HF_TOKEN
        env["GCP_CREDENTIALS_JSON"] = '{"type":"service_account"}'
        env["GATEWAY_AUTH_ISSUER"] = "https://tenant.auth0.com"
        env.pop("GATEWAY_AUTH_AUDIENCE", None)
        env.pop("GATEWAY_AUTH_CLIENT_ID", None)
        env.pop("GATEWAY_AUTH_CLIENT_SECRET", None)

        result = _run_bash(str(self.script), "staging", env=env)

        assert result.returncode != 0
        assert "Gateway auth config is partial." in result.stderr

    def test_fails_when_auth_required_but_gateway_auth_vars_missing(self):
        """Required auth must refuse deploy when the GitHub secrets are absent."""
        env = os.environ.copy()
        env["PE_UK_PRIVATE_HF_READ_TOKEN"] = FAKE_HF_TOKEN
        env["GCP_CREDENTIALS_JSON"] = '{"type":"service_account"}'
        env["GATEWAY_AUTH_REQUIRED"] = "1"
        for key in (
            "GATEWAY_AUTH_ISSUER",
            "GATEWAY_AUTH_AUDIENCE",
            "GATEWAY_AUTH_CLIENT_ID",
            "GATEWAY_AUTH_CLIENT_SECRET",
        ):
            env.pop(key, None)

        result = _run_bash(str(self.script), "staging", env=env)

        assert result.returncode != 0
        assert "GATEWAY_AUTH_REQUIRED is enabled" in result.stderr

    def test_requires_gcp_credentials(self):
        """Artifact credential synchronization must fail before deployment."""
        env = os.environ.copy()
        env["PE_UK_PRIVATE_HF_READ_TOKEN"] = FAKE_HF_TOKEN
        env.pop("GCP_CREDENTIALS_JSON", None)

        result = _run_bash(str(self.script), "staging", env=env)

        assert result.returncode != 0
        assert "GCP_CREDENTIALS_JSON is required" in result.stderr

    def test_creates_gateway_secret_with_normalized_issuer(self, tmp_path):
        """Should sync shared storage and gateway values and normalize issuer."""
        uv_calls_log = tmp_path / "uv_calls.log"
        fake_bin = tmp_path / "bin"
        fake_bin.mkdir()
        fake_uv = fake_bin / "uv"
        fake_uv.write_text('#!/bin/bash\nprintf "%s\\n" "$*" >> "$UV_CALLS_LOG"\n')
        fake_uv.chmod(0o755)

        env = os.environ.copy()
        env.update(
            {
                "PATH": f"{fake_bin}:{env['PATH']}",
                "UV_CALLS_LOG": str(uv_calls_log),
                "PE_UK_PRIVATE_HF_READ_TOKEN": FAKE_HF_TOKEN,
                "GCP_CREDENTIALS_JSON": '{"type":"service_account"}',
                "GATEWAY_AUTH_ISSUER": "https://tenant.auth0.com",
                "GATEWAY_AUTH_AUDIENCE": "https://simulation-api-beta.policyengine.org",
                "GATEWAY_AUTH_CLIENT_ID": "client-id",
                "GATEWAY_AUTH_CLIENT_SECRET": "client-secret",
                "GATEWAY_AUTH_REQUIRED": "1",
            }
        )

        result = _run_bash(str(self.script), "staging", env=env)

        assert result.returncode == 0, result.stderr
        calls = uv_calls_log.read_text()
        assert "run --frozen modal secret create gcp-credentials" in calls
        assert "--env=main --force" in calls
        assert "run --frozen modal secret create policyengine-gateway-auth" in calls
        assert "GATEWAY_AUTH_ISSUER=https://tenant.auth0.com/" in calls
        assert (
            "GATEWAY_AUTH_AUDIENCE=https://simulation-api-beta.policyengine.org"
            in calls
        )
        assert "GATEWAY_AUTH_REQUIRED=1" in calls
        assert "GATEWAY_AUTH_CLIENT_ID" not in calls
        assert "GATEWAY_AUTH_CLIENT_SECRET" not in calls

    def test_gcp_secret_sync_failure_stops_deployment(self, tmp_path):
        """A failed shared credential update must not be ignored."""
        uv_calls_log = tmp_path / "uv_calls.log"
        fake_bin = tmp_path / "bin"
        fake_bin.mkdir()
        fake_uv = fake_bin / "uv"
        fake_uv.write_text(
            "#!/bin/bash\n"
            'printf "%s\\n" "$*" >> "$UV_CALLS_LOG"\n'
            '[[ "$*" != *"gcp-credentials"* ]]\n'
        )
        fake_uv.chmod(0o755)

        env = os.environ.copy()
        env.update(
            {
                "PATH": f"{fake_bin}:{env['PATH']}",
                "UV_CALLS_LOG": str(uv_calls_log),
                "PE_UK_PRIVATE_HF_READ_TOKEN": FAKE_HF_TOKEN,
                "GCP_CREDENTIALS_JSON": '{"type":"service_account"}',
            }
        )
        for key in (
            "GATEWAY_AUTH_ISSUER",
            "GATEWAY_AUTH_AUDIENCE",
            "GATEWAY_AUTH_CLIENT_ID",
            "GATEWAY_AUTH_CLIENT_SECRET",
            "GATEWAY_AUTH_REQUIRED",
        ):
            env.pop(key, None)

        result = _run_bash(str(self.script), "staging", env=env)

        assert result.returncode != 0
        calls = uv_calls_log.read_text()
        assert "run --frozen modal secret create gcp-credentials" in calls
        assert "--env=main --force" in calls


class TestModalPrecompute:
    """Tests for modal-precompute.sh."""

    script = SCRIPTS_DIR / "modal-precompute.sh"

    def _run_with_fake_uv(
        self,
        tmp_path,
        *args,
        fake_output="MANIFEST_DIGEST=abc123",
        bucket="policyengine-sim-artifacts",
        with_github_output=True,
    ):
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        log_path = tmp_path / "uv-calls.log"
        github_output = tmp_path / "github-output.txt"
        uv_path = bin_dir / "uv"
        uv_path.write_text(
            "#!/bin/bash\n"
            'printf \'%s\\n\' "$*" >> "$UV_FAKE_LOG"\n'
            "printf '%s\\n' \"$UV_FAKE_OUTPUT\"\n",
            encoding="utf-8",
        )
        uv_path.chmod(0o755)

        env = os.environ.copy()
        env.update(
            {
                "PATH": f"{bin_dir}{os.pathsep}{env['PATH']}",
                "UV_FAKE_LOG": str(log_path),
                "UV_FAKE_OUTPUT": fake_output,
            }
        )
        if with_github_output:
            env["GITHUB_OUTPUT"] = str(github_output)
        else:
            env.pop("GITHUB_OUTPUT", None)
        if bucket is None:
            env.pop("POLICYENGINE_ARTIFACT_BUCKET", None)
        else:
            env["POLICYENGINE_ARTIFACT_BUCKET"] = bucket

        result = _run_bash(str(self.script), *args, env=env)
        calls = (
            log_path.read_text(encoding="utf-8").splitlines()
            if log_path.exists()
            else []
        )
        github_out = (
            github_output.read_text(encoding="utf-8") if github_output.exists() else ""
        )
        return result, calls, github_out

    def test_script_exists(self):
        """Script file should exist."""
        assert self.script.exists(), f"Script not found at {self.script}"

    def test_script_syntax(self):
        """Script should have valid bash syntax."""
        result = _run_bash("-n", str(self.script))
        assert result.returncode == 0, f"Syntax error: {result.stderr}"

    def test_requires_modal_environment_argument(self):
        """Should fail when no modal environment is provided."""
        result = _run_bash(str(self.script))
        assert result.returncode != 0, "Should fail without modal environment"

    def test_requires_artifact_bucket(self, tmp_path):
        """Should fail before invoking modal when the bucket env var is unset."""
        result, calls, _ = self._run_with_fake_uv(tmp_path, "staging", bucket=None)

        assert result.returncode != 0
        assert "POLICYENGINE_ARTIFACT_BUCKET is required" in result.stderr
        assert calls == [], "Should not invoke modal without a bucket"

    def test_requires_github_output_before_running(self, tmp_path):
        """A missing GITHUB_OUTPUT must fail fast, not after the compute."""
        result, calls, _ = self._run_with_fake_uv(
            tmp_path, "staging", with_github_output=False
        )

        assert result.returncode != 0
        assert "GITHUB_OUTPUT is required" in result.stderr
        # The local-run hint is printed literally, not expanded.
        assert 'export GITHUB_OUTPUT="$(mktemp)".' in result.stderr
        assert calls == [], "Should not invoke modal without GITHUB_OUTPUT"

    def test_runs_precompute_app_and_exports_digest(self, tmp_path):
        """Default run has no --force and the digest reaches GITHUB_OUTPUT."""
        result, calls, github_out = self._run_with_fake_uv(
            tmp_path,
            "staging",
            fake_output=(
                "Planning against gs://policyengine-sim-artifacts (force=False)\n"
                "MANIFEST_DIGEST=abc123\n"
                "Stopping app - local entrypoint completed."
            ),
        )

        assert result.returncode == 0, result.stderr
        run_call = next(call for call in calls if "modal run" in call)
        assert (
            "run --frozen modal run --env=staging src/modal/precompute_app.py"
            in run_call
        )
        assert "--force" not in run_call
        assert "manifest_digest=abc123" in github_out

    def test_takes_the_last_digest_line(self, tmp_path):
        """The MANIFEST_DIGEST= contract is last-line-wins."""
        result, _, github_out = self._run_with_fake_uv(
            tmp_path,
            "staging",
            fake_output="MANIFEST_DIGEST=old\nMANIFEST_DIGEST=new",
        )

        assert result.returncode == 0, result.stderr
        assert "manifest_digest=new" in github_out
        assert "manifest_digest=old" not in github_out

    def test_passes_force_when_requested(self, tmp_path):
        """A truthy force argument appends --force to the modal run."""
        result, calls, _ = self._run_with_fake_uv(tmp_path, "staging", "true")

        assert result.returncode == 0, result.stderr
        run_call = next(call for call in calls if "modal run" in call)
        assert run_call.endswith("--force")

    def test_precomputes_the_us_when_no_country_is_given(self, tmp_path):
        """Without a country argument the US is precomputed, as before."""
        result, calls, _ = self._run_with_fake_uv(tmp_path, "staging")

        assert result.returncode == 0, result.stderr
        run_call = next(call for call in calls if "modal run" in call)
        assert run_call.endswith("src/modal/precompute_app.py --country us")

    def test_passes_the_country_and_exports_its_digest(self, tmp_path):
        """The UK step runs the same precompute app with --country uk."""
        result, calls, github_out = self._run_with_fake_uv(
            tmp_path,
            "staging",
            "false",
            "uk",
            fake_output="MANIFEST_DIGEST=uk123",
        )

        assert result.returncode == 0, result.stderr
        run_call = next(call for call in calls if "modal run" in call)
        assert run_call == (
            "run --frozen modal run --env=staging "
            "src/modal/precompute_app.py --country uk"
        )
        assert github_out == "manifest_digest=uk123\n"

    def test_passes_the_country_with_force(self, tmp_path):
        """Force applies to whichever country the step precomputes."""
        result, calls, _ = self._run_with_fake_uv(tmp_path, "staging", "true", "uk")

        assert result.returncode == 0, result.stderr
        run_call = next(call for call in calls if "modal run" in call)
        assert run_call.endswith("src/modal/precompute_app.py --country uk --force")

    def test_deploy_workflow_precomputes_the_uk_after_the_us_and_before_deploy(
        self,
    ):
        """The UK step is the US step's twin, and its digest reaches the deploy."""
        reusable_workflow = (
            REPO_ROOT / ".github" / "workflows" / "simulation-deploy.reusable.yml"
        ).read_text(encoding="utf-8")
        executor_job = reusable_workflow[
            reusable_workflow.index("deploy_executor:") : reusable_workflow.index(
                "update_routing:"
            )
        ]
        assert "- name: Run UK artifact precompute" in executor_job

        us_step = executor_job[
            executor_job.index("- name: Run artifact precompute") : executor_job.index(
                "- name: Run UK artifact precompute"
            )
        ]
        uk_step = executor_job[
            executor_job.index(
                "- name: Run UK artifact precompute"
            ) : executor_job.index("- name: Select versioned executor app")
        ]
        assert "id: precompute_uk" in uk_step
        assert uk_step.rstrip().endswith(
            'modal-precompute.sh "${{ inputs.modal_environment }}" '
            '"${{ inputs.force_recompute }}" uk'
        )
        assert us_step.rstrip().endswith(
            'modal-precompute.sh "${{ inputs.modal_environment }}" '
            '"${{ inputs.force_recompute }}" us'
        )
        # Same environment as the US step, line for line.
        for env_line in (
            "MODAL_TOKEN_ID: ${{ secrets.MODAL_TOKEN_ID }}",
            "MODAL_TOKEN_SECRET: ${{ secrets.MODAL_TOKEN_SECRET }}",
            "POLICYENGINE_ARTIFACT_BUCKET: ${{ vars.POLICYENGINE_ARTIFACT_BUCKET }}",
            "working-directory: projects/policyengine-simulation-executor",
        ):
            assert env_line in us_step
            assert env_line in uk_step
        assert executor_job.index("Run UK artifact precompute") < executor_job.index(
            "Deploy versioned Modal executor"
        )
        assert (
            "uk_manifest_digest: ${{ steps.precompute_uk.outputs.manifest_digest }}"
            in executor_job
        )
        deploy_step = executor_job[
            executor_job.index("Deploy versioned Modal executor") : executor_job.index(
                "Run executor unit tests"
            )
        ]
        assert (
            "POLICYENGINE_UK_MANIFEST_DIGEST: "
            "${{ steps.precompute_uk.outputs.manifest_digest }}" in deploy_step
        )

    def test_fails_when_no_digest_line_is_emitted(self, tmp_path):
        """A run that never prints the digest contract must fail the job."""
        result, _, github_out = self._run_with_fake_uv(
            tmp_path,
            "staging",
            fake_output="Planning against gs://bucket (force=False)",
        )

        assert result.returncode != 0
        assert "no MANIFEST_DIGEST= line" in result.stderr
        assert "manifest_digest=" not in github_out

    def test_deploy_workflow_runs_precompute_before_deploy(self):
        """The executor job must precompute before deploying its Modal app."""
        reusable_workflow = (
            REPO_ROOT / ".github" / "workflows" / "simulation-deploy.reusable.yml"
        ).read_text(encoding="utf-8")

        executor_job = reusable_workflow[
            reusable_workflow.index("deploy_executor:") : reusable_workflow.index(
                "update_routing:"
            )
        ]
        assert executor_job.index("Run artifact precompute") < executor_job.index(
            "Deploy versioned Modal executor"
        )
        assert 'modal-precompute.sh "${{ inputs.modal_environment }}"' in executor_job
        assert (
            "POLICYENGINE_ARTIFACT_BUCKET: ${{ vars.POLICYENGINE_ARTIFACT_BUCKET }}"
            in executor_job
        )
        assert (
            "manifest_digest: ${{ steps.precompute.outputs.manifest_digest }}"
            in executor_job
        )

    def test_deploy_workflow_threads_force_recompute_to_script(self):
        """The manual recompute flag should reach the precompute script."""
        deploy_workflow = (
            REPO_ROOT / ".github" / "workflows" / "simulation-deploy.yml"
        ).read_text(encoding="utf-8")
        reusable_workflow = (
            REPO_ROOT / ".github" / "workflows" / "simulation-deploy.reusable.yml"
        ).read_text(encoding="utf-8")

        assert "force_recompute:" in deploy_workflow
        assert (
            "force_recompute: ${{ inputs.force_recompute || false }}" in deploy_workflow
        )
        assert "force_recompute:" in reusable_workflow
        assert (
            'modal-precompute.sh "${{ inputs.modal_environment }}" '
            '"${{ inputs.force_recompute }}"' in reusable_workflow
        )

    def test_deploy_workflow_threads_manifest_and_store_credentials_to_deploy(self):
        """The deploy step gets the digest, the store bucket, and GCP credentials.

        It resolves the manifest from GCS on the runner, so it needs all three.
        """
        reusable_workflow = (
            REPO_ROOT / ".github" / "workflows" / "simulation-deploy.reusable.yml"
        ).read_text(encoding="utf-8")

        deploy_step = reusable_workflow[
            reusable_workflow.index(
                "Deploy versioned Modal executor"
            ) : reusable_workflow.index("Run executor unit tests")
        ]
        assert (
            "POLICYENGINE_MANIFEST_DIGEST: "
            "${{ steps.precompute.outputs.manifest_digest }}" in deploy_step
        )
        assert (
            "POLICYENGINE_ARTIFACT_BUCKET: ${{ vars.POLICYENGINE_ARTIFACT_BUCKET }}"
            in deploy_step
        )
        assert "GCP_CREDENTIALS_JSON: ${{ secrets.GCP_CREDENTIALS_JSON }}" in (
            deploy_step
        )
        # The US and UK precompute, deploy, and record-marker steps each
        # carry the bucket var.
        assert (
            reusable_workflow.count(
                "POLICYENGINE_ARTIFACT_BUCKET: ${{ vars.POLICYENGINE_ARTIFACT_BUCKET }}"
            )
            == 4
        )

    def test_precompute_is_gated_by_the_shared_secret_sync(self):
        """All three deploy jobs wait for the shared preparation job."""
        reusable_workflow = (
            REPO_ROOT / ".github" / "workflows" / "simulation-deploy.reusable.yml"
        ).read_text(encoding="utf-8")

        sync_invocation = 'modal-sync-secrets.sh "${{ inputs.modal_environment }}"'
        assert reusable_workflow.count(sync_invocation) == 1
        executor_job = reusable_workflow[
            reusable_workflow.index("deploy_executor:") : reusable_workflow.index(
                "update_routing:"
            )
        ]
        assert "needs: prepare" in executor_job


class TestStage12CachePrecompute:
    """Tests for the independent Stage 12 cache deployment script."""

    script = SCRIPTS_DIR / "stage12-cache-precompute.sh"

    def _run_with_fake_uv(self, tmp_path, output: str, *args):
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        log_path = tmp_path / "uv-calls.log"
        github_output = tmp_path / "github-output.txt"
        uv_path = bin_dir / "uv"
        uv_path.write_text(
            "#!/bin/bash\n"
            'printf \'%s\\n\' "$*" >> "$UV_FAKE_LOG"\n'
            "printf '%s\\n' \"$UV_FAKE_OUTPUT\"\n",
            encoding="utf-8",
        )
        uv_path.chmod(0o755)
        env = {
            **os.environ,
            "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
            "UV_FAKE_LOG": str(log_path),
            "UV_FAKE_OUTPUT": output,
            "GITHUB_OUTPUT": str(github_output),
            "V2_PREBUILT_CACHE_BUCKET": "policyengine-stage12-cache-staging",
        }
        result = subprocess.run(
            ["bash", str(self.script), "staging", *args],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        calls = log_path.read_text(encoding="utf-8") if log_path.exists() else ""
        emitted = (
            github_output.read_text(encoding="utf-8") if github_output.exists() else ""
        )
        return result, calls, emitted

    def test_validates_syntax_and_exports_exact_manifest_digest(self, tmp_path):
        syntax = subprocess.run(
            ["bash", "-n", str(self.script)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert syntax.returncode == 0, syntax.stderr
        digest = "a" * 64

        result, calls, emitted = self._run_with_fake_uv(
            tmp_path,
            f"progress\nPREBUILT_CACHE_MANIFEST_DIGEST={digest}",
        )

        assert result.returncode == 0, result.stderr
        assert (
            "run --frozen modal run --env=staging src/modal/stage12_precompute_app.py"
            in calls
        )
        assert "--force" not in calls
        assert emitted == f"manifest_digest={digest}\n"

    def test_rejects_an_invalid_digest(self, tmp_path):
        result, calls, emitted = self._run_with_fake_uv(
            tmp_path,
            "PREBUILT_CACHE_MANIFEST_DIGEST=not-a-digest",
        )

        assert result.returncode != 0
        assert calls.strip() == (
            "run --frozen modal run --env=staging src/modal/stage12_precompute_app.py"
        )
        assert emitted == ""

    def test_v1_force_recompute_never_reaches_the_immutable_cache(self):
        """Nothing forces a rebuild of stored Stage 12 cache files.

        Stored files cannot be replaced, so a forced rebuild could only fail.
        """
        reusable_workflow = (
            REPO_ROOT / ".github" / "workflows" / "simulation-deploy.reusable.yml"
        ).read_text(encoding="utf-8")
        cache_step = next(
            line
            for line in reusable_workflow.splitlines()
            if "stage12-cache-precompute.sh" in line
        )

        assert cache_step.strip() == (
            "run: ../../.github/scripts/stage12-cache-precompute.sh "
            '"${{ inputs.modal_environment }}"'
        )
        assert "--force" not in self.script.read_text(encoding="utf-8")

    def test_stage12_cache_precompute_runs_the_given_country(self, tmp_path):
        digest = "b" * 64

        result, calls, emitted = self._run_with_fake_uv(
            tmp_path, f"PREBUILT_CACHE_MANIFEST_DIGEST={digest}", "uk"
        )

        assert result.returncode == 0, result.stderr
        assert calls.strip() == (
            "run --frozen modal run --env=staging "
            "src/modal/stage12_precompute_app.py --country uk"
        )
        assert emitted == f"manifest_digest={digest}\n"

    def test_stage12_cache_precompute_refuses_an_unknown_country(self, tmp_path):
        result, calls, emitted = self._run_with_fake_uv(
            tmp_path, "PREBUILT_CACHE_MANIFEST_DIGEST=" + "b" * 64, "fr"
        )

        assert result.returncode != 0
        assert calls == ""
        assert emitted == ""

    def test_the_v2_deploy_builds_the_uk_cache_and_passes_its_digest(self):
        workflow = (
            REPO_ROOT / ".github" / "workflows" / "simulation-deploy.reusable.yml"
        ).read_text(encoding="utf-8")
        # The jobs, not the inputs of the same names.
        job = workflow[
            workflow.index("\n  deploy_stage12_v2:\n") : workflow.index(
                "\n  publish_stage12_v2_manifest:\n"
            )
        ]
        steps = job.split("\n      - ")

        def step(marker: str) -> str:
            found = [text for text in steps if marker in text]
            assert len(found) == 1, f"{len(found)} steps match {marker!r}"
            return found[0]

        us_digest = "${{ steps.stage12_cache.outputs.manifest_digest }}"
        uk_digest = "${{ steps.stage12_cache_uk.outputs.manifest_digest }}"
        uk_cache = step("id: stage12_cache_uk")
        assert steps.index(step("id: stage12_cache\n")) < steps.index(uk_cache)
        assert uk_cache.rstrip().endswith(
            "run: ../../.github/scripts/stage12-cache-precompute.sh "
            '"${{ inputs.modal_environment }}" uk'
        )
        for variable in (
            "MODAL_TOKEN_ID: ${{ secrets.MODAL_TOKEN_ID }}",
            "MODAL_TOKEN_SECRET: ${{ secrets.MODAL_TOKEN_SECRET }}",
            "V2_PREBUILT_CACHE_BUCKET: ${{ vars.V2_PREBUILT_CACHE_BUCKET }}",
        ):
            assert variable in uk_cache
        assert f"PREBUILT_US_CACHE_MANIFEST_DIGEST: {us_digest}" in step("modal deploy")
        assert f"PREBUILT_UK_CACHE_MANIFEST_DIGEST: {uk_digest}" in step("modal deploy")
        assert (
            step("id: validation")
            .rstrip()
            .endswith(
                "stage12-validate-v2-workers.sh "
                '"${{ inputs.modal_environment }}" '
                '"${{ steps.stage12_cache.outputs.manifest_digest }}" '
                f'"{uk_digest}"'
            )
        )
        assert f"uk_cache_manifest_digest: {uk_digest}" in job

    def test_the_worker_validation_script_passes_the_uk_digest(self, tmp_path):
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        log_path = tmp_path / "uv-calls.log"
        (bin_dir / "uv").write_text(
            '#!/bin/bash\nprintf \'%s\\n\' "$*" >> "$UV_FAKE_LOG"\n',
            encoding="utf-8",
        )
        (bin_dir / "uv").chmod(0o755)
        github_output = tmp_path / "github-output.txt"
        env = {
            **os.environ,
            "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
            "UV_FAKE_LOG": str(log_path),
            "RUNNER_TEMP": str(tmp_path),
            "GITHUB_OUTPUT": str(github_output),
        }

        result = _run_bash(
            str(SCRIPTS_DIR / "stage12-validate-v2-workers.sh"),
            "staging",
            "c" * 64,
            "d" * 64,
            env=env,
        )

        assert result.returncode == 0, result.stderr
        assert log_path.read_text(encoding="utf-8").strip() == (
            "run --frozen python -m src.modal.utils.validate_v2_worker_release "
            f"--environment staging --cache-manifest-sha256 {'c' * 64} "
            f"--uk-cache-manifest-sha256 {'d' * 64} "
            f"--output {tmp_path}/v2-worker-validation.json"
        )


class TestModalRecordDeployment:
    """Tests for modal-record-deployment.sh."""

    script = SCRIPTS_DIR / "modal-record-deployment.sh"

    def _run_with_fake_uv(self, tmp_path, *args, bucket="policyengine-sim-artifacts"):
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        log_path = tmp_path / "uv-calls.log"
        uv_path = bin_dir / "uv"
        uv_path.write_text(
            '#!/bin/bash\nprintf \'%s\\n\' "$*" >> "$UV_FAKE_LOG"\n',
            encoding="utf-8",
        )
        uv_path.chmod(0o755)

        env = os.environ.copy()
        env.update(
            {
                "PATH": f"{bin_dir}{os.pathsep}{env['PATH']}",
                "UV_FAKE_LOG": str(log_path),
            }
        )
        if bucket is None:
            env.pop("POLICYENGINE_ARTIFACT_BUCKET", None)
        else:
            env["POLICYENGINE_ARTIFACT_BUCKET"] = bucket

        result = _run_bash(str(self.script), *args, env=env)
        calls = (
            log_path.read_text(encoding="utf-8").splitlines()
            if log_path.exists()
            else []
        )
        return result, calls

    def test_script_exists(self):
        """Script file should exist."""
        assert self.script.exists(), f"Script not found at {self.script}"

    def test_requires_environment_argument(self):
        """Should fail with no arguments."""
        result = _run_bash(str(self.script))
        assert result.returncode != 0

    def test_requires_manifest_digest_argument(self, tmp_path):
        """Should fail before invoking anything without a digest."""
        result, calls = self._run_with_fake_uv(tmp_path, "beta")

        assert result.returncode != 0
        assert calls == []

    def test_requires_uk_manifest_digest_argument(self, tmp_path):
        """Should fail before invoking anything without the UK digest."""
        result, calls = self._run_with_fake_uv(tmp_path, "beta", "digest-abc")

        assert result.returncode != 0
        assert "UK manifest digest required" in result.stderr
        assert calls == []

    def test_requires_artifact_bucket(self, tmp_path):
        """Should fail before invoking anything without the bucket env."""
        result, calls = self._run_with_fake_uv(
            tmp_path, "beta", "digest-abc", "digest-uk", bucket=None
        )

        assert result.returncode != 0
        assert "POLICYENGINE_ARTIFACT_BUCKET is required" in result.stderr
        assert calls == []

    def test_invokes_the_recorder_module(self, tmp_path):
        """The exact python -m invocation, environment and both digests threaded."""
        result, calls = self._run_with_fake_uv(
            tmp_path, "beta", "digest-abc", "digest-uk"
        )

        assert result.returncode == 0, result.stderr
        assert calls == [
            "run --frozen python -m src.modal.utils.record_deployment "
            "--environment beta --manifest-digest digest-abc "
            "--uk-manifest-digest digest-uk"
        ]

    def test_deploy_workflow_records_marker(self):
        """Both deployment legs write the artifact-GC liveness marker."""
        reusable_workflow = (
            REPO_ROOT / ".github" / "workflows" / "simulation-deploy.reusable.yml"
        ).read_text(encoding="utf-8")

        invocation = (
            'modal-record-deployment.sh "${{ inputs.release_environment }}" '
            '"${{ needs.deploy_executor.outputs.manifest_digest }}" '
            '"${{ needs.deploy_executor.outputs.uk_manifest_digest }}"'
        )
        assert invocation in reusable_workflow

        # The payload builder maps missing env vars to empty strings, so a
        # silent rename here would empty the marker's fields — assert every
        # env line the step feeds it.
        marker_step = reusable_workflow[
            reusable_workflow.index("Record deployment marker") :
        ]
        marker_step = marker_step[: marker_step.index("authenticated_test:")]
        for env_line in (
            "POLICYENGINE_ARTIFACT_BUCKET: ${{ vars.POLICYENGINE_ARTIFACT_BUCKET }}",
            "GCP_CREDENTIALS_JSON: ${{ secrets.GCP_CREDENTIALS_JSON }}",
            "POLICYENGINE_VERSION: ${{ needs.prepare.outputs.policyengine_version }}",
            "POLICYENGINE_US_VERSION: ${{ needs.prepare.outputs.us_version }}",
            "POLICYENGINE_UK_VERSION: ${{ needs.prepare.outputs.uk_version }}",
            "US_DATA_VERSION: ${{ needs.prepare.outputs.us_data_version }}",
            "UK_DATA_VERSION: ${{ needs.prepare.outputs.uk_data_version }}",
        ):
            assert env_line in marker_step, f"marker step is missing: {env_line}"


class TestModalGetUrl:
    """Tests for modal-get-url.sh."""

    script = SCRIPTS_DIR / "modal-get-url.sh"

    def test_script_exists(self):
        """Script file should exist."""
        assert self.script.exists(), f"Script not found at {self.script}"

    def test_script_syntax(self):
        """Script should have valid bash syntax."""
        result = _run_bash("-n", str(self.script))
        assert result.returncode == 0, f"Syntax error: {result.stderr}"

    def test_requires_modal_environment_argument(self):
        """Should fail when no modal environment is provided."""
        result = _run_bash(str(self.script))
        assert result.returncode != 0, "Should fail without modal environment"


class TestModalSetupEnvironments:
    """Tests for modal-setup-environments.sh."""

    script = SCRIPTS_DIR / "modal-setup-environments.sh"

    def test_script_exists(self):
        """Script file should exist."""
        assert self.script.exists(), f"Script not found at {self.script}"

    def test_script_syntax(self):
        """Script should have valid bash syntax."""
        result = _run_bash("-n", str(self.script))
        assert result.returncode == 0, f"Syntax error: {result.stderr}"


class TestSimulationRunIntegTests:
    """Tests for simulation-run-integ-tests.sh."""

    script = SCRIPTS_DIR / "simulation-run-integ-tests.sh"

    def test_script_exists(self):
        """Script file should exist."""
        assert self.script.exists(), f"Script not found at {self.script}"

    def test_script_syntax(self):
        """Script should have valid bash syntax."""
        result = _run_bash("-n", str(self.script))
        assert result.returncode == 0, f"Syntax error: {result.stderr}"

    def test_requires_environment_argument(self):
        """Should fail when no environment is provided."""
        result = _run_bash(str(self.script))
        assert result.returncode != 0, "Should fail without environment"

    def test_requires_base_url_argument(self):
        """Should fail when no base URL is provided."""
        result = _run_bash(str(self.script), "beta")
        assert result.returncode != 0, "Should fail without base URL"

    def test_fails_when_auth_config_is_partial(self):
        """Should fail before running tests if token-mint config is partial."""
        env = os.environ.copy()
        env["SIMULATION_TEST_AUTH_ISSUER"] = "https://tenant.auth0.com/"
        env.pop("SIMULATION_TEST_AUTH_AUDIENCE", None)
        env.pop("SIMULATION_TEST_AUTH_CLIENT_ID", None)
        env.pop("SIMULATION_TEST_AUTH_CLIENT_SECRET", None)

        result = _run_bash(str(self.script), "beta", "https://example.com", env=env)

        assert result.returncode != 0
        assert "Simulation integration-test auth config is partial." in result.stderr

    def test_fails_when_auth_required_but_auth_vars_missing(self):
        """Required auth must not run tests unauthenticated."""
        env = os.environ.copy()
        env["SIMULATION_TEST_AUTH_REQUIRED"] = "1"
        for key in (
            "SIMULATION_TEST_AUTH_ISSUER",
            "SIMULATION_TEST_AUTH_AUDIENCE",
            "SIMULATION_TEST_AUTH_CLIENT_ID",
            "SIMULATION_TEST_AUTH_CLIENT_SECRET",
        ):
            env.pop(key, None)

        result = _run_bash(str(self.script), "beta", "https://example.com", env=env)

        assert result.returncode != 0
        assert "SIMULATION_TEST_AUTH_REQUIRED is enabled" in result.stderr

    def test_exports_us_and_uk_model_versions_to_integration_tests(self, tmp_path):
        """Deploy-extracted model versions should reach the pytest settings."""
        uv_calls_log = tmp_path / "uv_calls.log"
        fake_bin = tmp_path / "bin"
        fake_bin.mkdir()
        fake_uv = fake_bin / "uv"
        fake_uv.write_text(
            "#!/bin/bash\n"
            'printf "%s|base=%s|us=%s|uk=%s\\n" "$*" '
            '"${simulation_integ_test_base_url:-}" '
            '"${simulation_integ_test_us_model_version:-}" '
            '"${simulation_integ_test_uk_model_version:-}" >> "$UV_CALLS_LOG"\n'
        )
        fake_uv.chmod(0o755)

        env = os.environ.copy()
        env["PATH"] = f"{fake_bin}:{env['PATH']}"
        env["UV_CALLS_LOG"] = str(uv_calls_log)
        for key in (
            "SIMULATION_TEST_AUTH_REQUIRED",
            "SIMULATION_TEST_AUTH_ISSUER",
            "SIMULATION_TEST_AUTH_AUDIENCE",
            "SIMULATION_TEST_AUTH_CLIENT_ID",
            "SIMULATION_TEST_AUTH_CLIENT_SECRET",
        ):
            env.pop(key, None)

        result = _run_bash(
            str(self.script),
            "prod",
            "https://example.com",
            "1.690.7",
            "2.88.20",
            env=env,
            cwd=REPO_ROOT,
        )

        assert result.returncode == 0, f"Script failed: {result.stderr}"
        log = uv_calls_log.read_text()
        assert "run --frozen pytest tests/simulation/ -v -m not beta_only" in log
        assert "base=https://example.com" in log
        assert "us=1.690.7" in log
        assert "uk=2.88.20" in log

    @pytest.mark.parametrize(
        ("environment", "pytest_invocation"),
        [
            # Seven pytest-xdist workers: one for each of the six beta_only
            # calculation tests, and one for the xdist_group that holds every
            # other test (tests/simulation/conftest.py). --dist loadgroup keeps
            # a group on one worker; --durations lists every test phase that
            # took a second or more.
            (
                "beta",
                "run --frozen pytest tests/simulation/ -v -n 7 --dist loadgroup "
                "--durations=0 --durations-min=1.0",
            ),
            # No workflow runs the prod branch (rule
            # sim.contracts.full-integration-beta-only), and it runs no
            # calculation tests, so it stays in one process.
            ("prod", "run --frozen pytest tests/simulation/ -v -m not beta_only"),
        ],
    )
    def test_runs_the_environment_s_pytest_invocation(
        self, tmp_path, environment, pytest_invocation
    ):
        """Each environment runs exactly its pytest invocation after the sync."""
        run = _run_integration_tests_script(tmp_path, environment)

        assert run.result.returncode == 0, f"Script failed: {run.result.stderr}"
        assert run.uv_calls == ["sync --extra test --frozen", pytest_invocation]

    def test_beta_pytest_receives_the_minted_token_and_deployment_settings(
        self, tmp_path
    ):
        """Every setting the tests read reaches pytest as an exported variable.

        pytest-xdist starts each worker as a child process of this pytest
        process, so the workers see the same variables.
        """
        run = _run_integration_tests_script(
            tmp_path,
            "beta",
            extra_environment={
                "SIMULATION_TEST_AUTH_REQUIRED": "1",
                "SIMULATION_TEST_AUTH_ISSUER": "https://tenant.example.test/",
                "SIMULATION_TEST_AUTH_AUDIENCE": "https://simulation.example.test",
                "SIMULATION_TEST_AUTH_CLIENT_ID": "test-client-id",
                "SIMULATION_TEST_AUTH_CLIENT_SECRET": "test-client-secret",
            },
        )

        assert run.result.returncode == 0, f"Script failed: {run.result.stderr}"
        assert run.pytest_environment == {
            "simulation_integ_test_access_token": MINTED_ACCESS_TOKEN,
            "simulation_integ_test_base_url": "https://candidate.example.test",
            "simulation_integ_test_gateway_auth_required": "1",
            "simulation_integ_test_uk_model_version": "2.88.20",
            "simulation_integ_test_us_model_version": "1.690.7",
        }


class TestAllScriptsHaveShebang:
    """Verify all scripts have proper shebang and error handling."""

    def test_all_scripts_have_shebang(self, all_modal_scripts):
        """All scripts should start with #!/bin/bash."""
        for script in all_modal_scripts:
            with script.open() as f:
                first_line = f.readline().strip()
            assert first_line == "#!/bin/bash", f"{script.name} missing shebang"

    def test_all_scripts_have_strict_mode(self, all_modal_scripts):
        """All scripts should use set -euo pipefail for safety."""
        for script in all_modal_scripts:
            content = script.read_text()
            assert "set -euo pipefail" in content, f"{script.name} missing strict mode"

    def test_all_scripts_have_valid_syntax(self, all_modal_scripts):
        """All scripts should pass bash syntax check."""
        for script in all_modal_scripts:
            result = _run_bash("-n", str(script))
            assert result.returncode == 0, (
                f"{script.name} has syntax errors: {result.stderr}"
            )
