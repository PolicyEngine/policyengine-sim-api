"""How the output file library is tested on API v1's Python and published to PyPI.

``policyengine-simulation-output-files`` installs on Python 3.11 and later, so
that API v1 can read the workers' output files with it. pr.yml tests it on the
Python versions API v1 supports as well as the workers' 3.13, and
publish-clients.yml publishes it after the generated client.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from workflow_script_support import (
    REPOSITORY_ROOT,
    WORKFLOWS_DIR,
    FakeCommands,
    run_script,
)

LIBRARY = "libs/policyengine-simulation-output-files"
BUILD_CLIENT = "build-simulation-api-client.sh"
BUILD_LIBRARY = "build-simulation-output-files.sh"
CLIENT_DIST = "projects/policyengine-simulation-entry/artifacts/clients/python/dist/"
UPLOAD_ACTION = "pypa/gh-action-pypi-publish"
LIBRARY_PYPROJECT = """\
[project]
name = "policyengine-simulation-output-files"
version = "0.1.0"
requires-python = ">=3.11"
"""


@pytest.fixture
def fakes(tmp_path: Path) -> FakeCommands:
    return FakeCommands.create(tmp_path)


def _jobs(workflow_name: str) -> dict:
    workflow = yaml.safe_load(
        (WORKFLOWS_DIR / workflow_name).read_text(encoding="utf-8")
    )
    return workflow["jobs"]


def _uploads(job: dict) -> list[str]:
    """Return the directory each PyPI upload step of ``job`` uploads."""
    return [
        step["with"]["packages-dir"]
        for step in job["steps"]
        if step.get("uses", "").startswith(UPLOAD_ACTION)
    ]


# --- pr.yml ---------------------------------------------------------------


def test_the_library_is_tested_on_the_workers_python():
    assert LIBRARY in _jobs("pr.yml")["test"]["strategy"]["matrix"]["project"]


def test_the_library_is_tested_on_api_v1s_python_versions():
    job = _jobs("pr.yml").get("output-files-api-v1-python")

    assert job is not None
    assert job["strategy"]["matrix"]["python-version"] == ["3.11", "3.12"]
    commands = {
        step["run"]: step.get("working-directory")
        for step in job["steps"]
        if "run" in step
    }
    # --python, so the tests can't run on another Python uv finds first.
    assert commands == {
        "uv sync --frozen --extra test --python ${{ matrix.python-version }}": LIBRARY,
        "uv run --frozen --python ${{ matrix.python-version }} pytest tests/ -v": (
            LIBRARY
        ),
    }


# --- publish-clients.yml --------------------------------------------------


def test_the_library_is_published_after_the_client_in_a_job_of_its_own():
    """The upload action doesn't support two uploads in one job."""
    jobs = _jobs("publish-clients.yml")

    assert {job_id: _uploads(job) for job_id, job in jobs.items()} == {
        "publish": [CLIENT_DIST],
        "publish-output-files": [f"{LIBRARY}/dist/"],
    }
    # The library's job is skipped when the client's is, and runs after it, so
    # a failed library upload never stops the client's.
    library_job = jobs["publish-output-files"]
    assert library_job["needs"] == "publish"
    assert "if" not in library_job


def test_the_librarys_job_signs_in_to_pypi_as_the_clients_does():
    jobs = _jobs("publish-clients.yml")
    library_job = jobs.get("publish-output-files", {})

    assert library_job.get("environment") == "pypi"
    for key in ("environment", "permissions"):
        assert library_job.get(key) == jobs["publish"][key]


def test_the_librarys_job_builds_the_clients_version_with_the_tested_script():
    """GitHub keeps the client job's output when only the library's job runs again."""
    jobs = _jobs("publish-clients.yml")
    client_build = next(
        step for step in jobs["publish"]["steps"] if BUILD_CLIENT in step.get("run", "")
    )
    library_builds = [
        step for step in jobs["publish-output-files"]["steps"] if "run" in step
    ]

    assert client_build.get("id") == "build-client"
    assert jobs["publish"].get("outputs") == {
        "version": "${{ steps.build-client.outputs.version }}"
    }
    assert [step["run"] for step in library_builds] == [
        f".github/scripts/{BUILD_LIBRARY} {LIBRARY}"
    ]
    assert library_builds[0]["env"] == {
        "VERSION": "${{ needs.publish.outputs.version }}"
    }


# --- build-simulation-output-files.sh -------------------------------------


def _library(tmp_path: Path) -> Path:
    library = tmp_path / "library"
    library.mkdir()
    (library / "pyproject.toml").write_text(LIBRARY_PYPROJECT, encoding="utf-8")
    return library


def _build_library(fakes: FakeCommands, tmp_path: Path, *args: str, **env):
    fakes.add("uv", 'pwd > "$FAKE_UV_CWD"\nexit "${FAKE_UV_EXIT:-0}"\n')
    return run_script(
        BUILD_LIBRARY, *args, env=fakes.env(FAKE_UV_CWD=str(tmp_path / "cwd"), **env)
    )


def test_the_build_gives_the_library_the_version_it_is_passed(fakes, tmp_path):
    library = _library(tmp_path)

    result = _build_library(fakes, tmp_path, str(library), VERSION="0.20261225.57")

    assert result.returncode == 0, result.stderr
    assert (library / "pyproject.toml").read_text(
        encoding="utf-8"
    ) == LIBRARY_PYPROJECT.replace('version = "0.1.0"', 'version = "0.20261225.57"')
    assert [path.name for path in library.iterdir()] == ["pyproject.toml"]
    assert fakes.calls() == [["uv", "build"]]
    build_directory = Path((tmp_path / "cwd").read_text(encoding="utf-8").strip())
    assert build_directory.resolve() == library.resolve()


def test_the_script_sets_the_librarys_own_version(fakes, tmp_path):
    library = tmp_path / "library"
    library.mkdir()
    committed = (REPOSITORY_ROOT / LIBRARY / "pyproject.toml").read_text(
        encoding="utf-8"
    )
    (library / "pyproject.toml").write_text(committed, encoding="utf-8")

    result = _build_library(fakes, tmp_path, str(library), VERSION="0.20261225.57")

    assert result.returncode == 0, result.stderr
    assert (library / "pyproject.toml").read_text(
        encoding="utf-8"
    ) == committed.replace('version = "0.1.0"', 'version = "0.20261225.57"')


def test_the_build_fails_when_uv_fails(fakes, tmp_path):
    result = _build_library(
        fakes,
        tmp_path,
        str(_library(tmp_path)),
        VERSION="0.20261225.57",
        FAKE_UV_EXIT="1",
    )

    assert result.returncode == 1


def test_the_build_requires_a_version(fakes, tmp_path):
    """The workflow passes an empty value if the client's job reported none."""
    library = _library(tmp_path)

    result = _build_library(fakes, tmp_path, str(library), VERSION="")

    assert result.returncode != 0
    assert "VERSION is required" in result.stderr
    assert (library / "pyproject.toml").read_text(encoding="utf-8") == LIBRARY_PYPROJECT
    assert fakes.calls() == []
