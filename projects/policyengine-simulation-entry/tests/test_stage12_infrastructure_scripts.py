"""Tests of the two scripts the deployment runs for API v2's workers' resources.

``stage12-validate-infrastructure.sh`` checks that the pre-provisioned Secret
Manager secrets, Cloud Storage buckets and UK geography lookup file are usable
with the workers' credential. ``stage12-sync-modal-secrets.sh`` copies the
bucket names and that credential into the workers' Modal secrets. Each test
runs a script with fake gcloud and uv commands first on PATH.
"""

from __future__ import annotations

import json
import os
import subprocess
import textwrap
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / ".github/scripts/stage12-validate-infrastructure.sh"
SYNC_SCRIPT = REPO_ROOT / ".github/scripts/stage12-sync-modal-secrets.sh"
DEPLOY_WORKFLOW = REPO_ROOT / ".github/workflows/simulation-deploy.reusable.yml"


def _run_bash(
    *arguments: str, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    """Run bash on a repository script, capturing text output; a failure is returned."""
    return subprocess.run(
        ["bash", *arguments],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )


PROJECT_ID = "policyengine-simulation-entry"
MODAL_SERVICE_ACCOUNT = f"stage12-modal-staging@{PROJECT_ID}.iam.gserviceaccount.com"
ENTRYPOINT_SERVICE_ACCOUNT = (
    f"simulation-entry-staging@{PROJECT_ID}.iam.gserviceaccount.com"
)
DEPLOY_SERVICE_ACCOUNT = f"simulation-entry-deploy@{PROJECT_ID}.iam.gserviceaccount.com"
ARTIFACT_BUCKET = "policyengine-stage12-staging-artifacts"
CACHE_BUCKET = "policyengine-stage12-staging-cache"
OUTPUT_BUCKET = "policyengine-v2-staging-simulation-outputs"
CREDENTIALS = json.dumps(
    {"type": "service_account", "client_email": MODAL_SERVICE_ACCOUNT}
)
SECRET_NAMES = {
    "STAGE12_MODAL_TOKEN_ID_SECRET_NAME": "modal-token-id",
    "STAGE12_MODAL_TOKEN_SECRET_SECRET_NAME": "modal-token-secret",
    "STAGE12_GCP_CREDENTIALS_SECRET_NAME": "stage12-staging-modal-gcp-credentials",
}

# Stands in for gcloud: Secret Manager values come from a JSON file, and
# Cloud Storage objects are files under FAKE_GCS_OBJECTS/<bucket>/<path>.
FAKE_GCLOUD = textwrap.dedent("""\
    #!/usr/bin/env python3
    import json
    import os
    import shutil
    import sys
    from pathlib import Path

    with open(os.environ["FAKE_GCLOUD_LOG"], "a", encoding="utf-8") as log:
        log.write(" ".join(sys.argv[1:]) + "\\n")
    arguments = [value for value in sys.argv[1:] if not value.startswith("--account=")]
    objects = Path(os.environ["FAKE_GCS_OBJECTS"])
    secrets = json.loads(Path(os.environ["FAKE_SECRETS"]).read_text(encoding="utf-8"))


    def object_file(uri):
        return objects / uri.removeprefix("gs://")


    if arguments[:3] == ["secrets", "versions", "list"]:
        print("1")
    elif arguments[:3] == ["secrets", "versions", "access"]:
        sys.stdout.write(secrets[arguments[arguments.index("--secret") + 1]])
    elif arguments[:2] == ["secrets", "get-iam-policy"]:
        members = [
            f"serviceAccount:{account}"
            for account in os.environ["FAKE_SECRET_ACCESSORS"].split()
        ]
        binding = {"role": "roles/secretmanager.secretAccessor", "members": members}
        print(json.dumps({"bindings": [binding]}))
    elif arguments[:2] == ["auth", "activate-service-account"]:
        pass
    elif arguments[:2] == ["storage", "cp"]:
        source, destination = arguments[2], arguments[3]
        if source.startswith("gs://"):
            shutil.copyfile(object_file(source), destination)
        else:
            object_file(destination).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, object_file(destination))
    elif arguments[:2] == ["storage", "rm"]:
        object_file(arguments[2]).unlink()
    else:
        sys.exit(f"unexpected gcloud call: {arguments}")
""")

# Stands in for uv: a Modal secret is kept as FAKE_MODAL_SECRETS/<name>.json.
FAKE_UV = textwrap.dedent("""\
    #!/usr/bin/env python3
    import os
    import shutil
    import sys
    from pathlib import Path

    arguments = sys.argv[1:]
    with open(os.environ["FAKE_UV_LOG"], "a", encoding="utf-8") as log:
        log.write(" ".join(arguments) + "\\n")
    if arguments[2:5] == ["modal", "secret", "create"]:
        secret_file = Path(os.environ["FAKE_MODAL_SECRETS"]) / f"{arguments[5]}.json"
        shutil.copyfile(arguments[arguments.index("--from-json") + 1], secret_file)
""")


def _fake_command_environment(tmp_path: Path) -> dict[str, str]:
    """Return an environment whose gcloud and uv are the fakes above."""
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    for name, source in (("gcloud", FAKE_GCLOUD), ("uv", FAKE_UV)):
        command = fake_bin / name
        command.write_text(source, encoding="utf-8")
        command.chmod(0o755)
    for directory in ("objects", "modal-secrets", "tmp"):
        (tmp_path / directory).mkdir()
    lookup = tmp_path / "objects/policyengine-uk-data-private/constituencies_2024.csv"
    lookup.parent.mkdir(parents=True)
    lookup.write_text("code,name\n", encoding="utf-8")
    secrets = tmp_path / "secrets.json"
    secrets.write_text(
        json.dumps({SECRET_NAMES["STAGE12_GCP_CREDENTIALS_SECRET_NAME"]: CREDENTIALS}),
        encoding="utf-8",
    )
    return {
        "PATH": f"{fake_bin}{os.pathsep}{os.environ['PATH']}",
        "HOME": str(tmp_path),
        "TMPDIR": str(tmp_path / "tmp"),
        "FAKE_GCLOUD_LOG": str(tmp_path / "gcloud-calls.log"),
        "FAKE_UV_LOG": str(tmp_path / "uv-calls.log"),
        "FAKE_GCS_OBJECTS": str(tmp_path / "objects"),
        "FAKE_MODAL_SECRETS": str(tmp_path / "modal-secrets"),
        "FAKE_SECRETS": str(secrets),
        "FAKE_SECRET_ACCESSORS": (
            f"{ENTRYPOINT_SERVICE_ACCOUNT} {DEPLOY_SERVICE_ACCOUNT}"
        ),
        "STAGE12_GCP_PROJECT_ID": PROJECT_ID,
        "STAGE12_ARTIFACT_BUCKET": ARTIFACT_BUCKET,
        "STAGE12_CACHE_BUCKET": CACHE_BUCKET,
        "V2_SIMULATION_OUTPUT_BUCKET": OUTPUT_BUCKET,
        **SECRET_NAMES,
    }


def _validation_environment(tmp_path: Path) -> dict[str, str]:
    return {
        **_fake_command_environment(tmp_path),
        "STAGE12_ENVIRONMENT": "staging",
        "STAGE12_ENTRYPOINT_SERVICE_ACCOUNT": ENTRYPOINT_SERVICE_ACCOUNT,
        "STAGE12_DEPLOY_SERVICE_ACCOUNT": DEPLOY_SERVICE_ACCOUNT,
        "STAGE12_MODAL_SERVICE_ACCOUNT": MODAL_SERVICE_ACCOUNT,
    }


def _sync_environment(tmp_path: Path) -> dict[str, str]:
    return {
        **_fake_command_environment(tmp_path),
        "MODAL_TOKEN_ID": "token-id",
        "MODAL_TOKEN_SECRET": "token-secret",
    }


def _calls(log_file: str) -> list[str]:
    log_path = Path(log_file)
    return (
        log_path.read_text(encoding="utf-8").splitlines() if log_path.exists() else []
    )


def _secrets_called(log_file: str, *command: str) -> set[str]:
    """Return the secret names a ``gcloud secrets <command>`` call named."""
    names = set()
    for call in _calls(log_file):
        words = call.split()
        if words[: len(command)] != list(command):
            continue
        if "--secret" in words:
            names.add(words[words.index("--secret") + 1])
        else:
            names.add(words[len(command)])
    return names


def test_infrastructure_validation_needs_no_database_secret(tmp_path: Path) -> None:
    environment = _validation_environment(tmp_path)

    result = _run_bash(str(SCRIPT), env=environment)

    assert result.returncode == 0, result.stderr
    gcloud_log = environment["FAKE_GCLOUD_LOG"]
    assert _secrets_called(gcloud_log, "secrets", "versions", "list") == set(
        SECRET_NAMES.values()
    )
    assert _secrets_called(gcloud_log, "secrets", "get-iam-policy") == set(
        SECRET_NAMES.values()
    )
    assert _secrets_called(gcloud_log, "secrets", "versions", "access") == {
        SECRET_NAMES["STAGE12_GCP_CREDENTIALS_SECRET_NAME"]
    }
    # It runs no Python program, so it installs no packages.
    assert _calls(environment["FAKE_UV_LOG"]) == []


def test_modal_secret_sync_gives_workers_the_buckets_and_no_database_login(
    tmp_path: Path,
) -> None:
    environment = _sync_environment(tmp_path)

    result = _run_bash(str(SYNC_SCRIPT), "staging", env=environment)

    assert result.returncode == 0, result.stderr
    secrets = tmp_path / "modal-secrets"
    runtime = json.loads(
        (secrets / "stage12-evaluation-runtime.json").read_text(encoding="utf-8")
    )
    assert runtime == {
        "STAGE12_ARTIFACT_BUCKET": ARTIFACT_BUCKET,
        "STAGE12_CACHE_BUCKET": CACHE_BUCKET,
        "V2_SIMULATION_OUTPUT_BUCKET": OUTPUT_BUCKET,
    }
    credentials = json.loads(
        (secrets / "stage12-evaluation-gcp-credentials.json").read_text(
            encoding="utf-8"
        )
    )
    assert credentials == {"GOOGLE_APPLICATION_CREDENTIALS_JSON": CREDENTIALS}
    assert _secrets_called(
        environment["FAKE_GCLOUD_LOG"], "secrets", "versions", "access"
    ) == {SECRET_NAMES["STAGE12_GCP_CREDENTIALS_SECRET_NAME"]}


def test_infrastructure_validation_job_installs_no_python_packages() -> None:
    jobs = yaml.safe_load(DEPLOY_WORKFLOW.read_text(encoding="utf-8"))["jobs"]
    steps = jobs["configure_stage12_v2"]["steps"]

    actions = [step["uses"].partition("@")[0] for step in steps if "uses" in step]
    assert "actions/setup-python" not in actions
    assert "astral-sh/setup-uv" not in actions
    assert not [step for step in steps if "uv " in step.get("run", "")]
