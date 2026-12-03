"""Tests for the script that stops replaced v2 apps' household containers.

A production deploy keeps one container running for each household function
of the v2 app it deploys, and every .py version's app stays deployed. Once
the deploy has moved the v2 manifest's default, the script sets the minimum
to 0 on the household functions of every other deployed v2 app in the
environment. Each test runs it against a manifest store held in memory, the
JSON ``modal app list --json`` prints, and fake Modal functions that record
each ``update_autoscaler`` call, so no test reaches Modal.
"""

from __future__ import annotations

import json
import subprocess
import sys
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from policyengine_simulation_contract.stage12_bundle import (
    Stage12BundleManifest,
    Stage12CountryBundle,
    Stage12Dataset,
)
from policyengine_simulation_contract.stage12_manifest import (
    V2_VERSION_MANIFEST_NAME,
    V2CountryWorker,
    V2WorkerValidation,
    V2WorkerVersion,
    add_v2_worker,
    move_v2_default,
    v2_application_name,
    write_v2_manifest,
)
from src.modal.utils import lower_replaced_household_containers as lowering

CORE_PACKAGE_VERSION = "3.33.3"
BUNDLE_MANIFEST_SHA256 = "b" * 64
HOUSEHOLD_FUNCTIONS = ("calculate_household_us", "calculate_household_uk")
OLDEST = "6.19.0"
OLDER = "6.20.4"
NEWEST = "6.21.0"
# A version whose application name has letters, so a listing can differ from
# it in letter case only.
PRERELEASE = "6.22.0rc1"


class NotFoundError(Exception):
    """Stands in for ``modal.exception.NotFoundError``.

    Under pytest, ``modal`` resolves to this project's ``src/modal``, so the
    tests give the script a stand-in ``modal`` with this error class.
    """


@pytest.fixture(autouse=True)
def stand_in_modal(monkeypatch):
    """Give the script a ``modal`` whose lookups each test sets."""
    monkeypatch.setattr(
        lowering,
        "modal",
        SimpleNamespace(
            exception=SimpleNamespace(NotFoundError=NotFoundError),
            Function=SimpleNamespace(from_name=None),
            Dict=SimpleNamespace(from_name=None),
        ),
    )


def _country_bundle(country: str) -> Stage12CountryBundle:
    package = f"policyengine-{country}"
    dataset = f"populace_{country}_2024"
    revision = f"{dataset}-revision"
    return Stage12CountryBundle(
        country=country,
        country_package_name=package,
        country_package_version="2.1.0",
        country_package_requirement=f"{package}==2.1.0",
        data_package_name="populace-data",
        data_package_version="0.1.0",
        data_release_version=revision,
        data_artifact_revision=revision,
        default_dataset=dataset,
        default_dataset_uri=f"hf://policyengine/data/{dataset}.h5@{revision}",
        datasets=(
            Stage12Dataset(
                identity=dataset,
                uri=f"hf://policyengine/data/{dataset}.h5@{revision}",
                artifact_revision=revision,
                sha256="a" * 64,
                repo_type="dataset",
            ),
        ),
    )


def _worker(policyengine_version: str) -> V2WorkerVersion:
    """Return a validated worker with household functions for both countries."""
    application_name = v2_application_name(policyengine_version)
    return V2WorkerVersion(
        application_name=application_name,
        report_coordinator_callable="coordinate_report",
        countries=tuple(
            V2CountryWorker(
                country=country,
                economy_capable=True,
                single_simulation_callable=f"run_single_simulation_{country}",
                household_callable=f"calculate_household_{country}",
            )
            for country in ("us", "uk")
        ),
        bundle=Stage12BundleManifest(
            policyengine_version=policyengine_version,
            policyengine_requirement=f"policyengine=={policyengine_version}",
            core_package_version=CORE_PACKAGE_VERSION,
            core_package_requirement=f"policyengine-core=={CORE_PACKAGE_VERSION}",
            countries=tuple(_country_bundle(country) for country in ("us", "uk")),
        ),
        bundle_manifest_sha256=BUNDLE_MANIFEST_SHA256,
        validation=V2WorkerValidation(
            validated=True,
            application_name=application_name,
            bundle_manifest_sha256=BUNDLE_MANIFEST_SHA256,
            validated_at=datetime(2026, 11, 10, tzinfo=UTC),
            validation_invocation_id="validation-1",
            country_validation_invocation_ids={
                country: f"validation-{country}" for country in ("us", "uk")
            },
            household_validation_invocation_ids={
                country: f"household-validation-{country}" for country in ("us", "uk")
            },
        ),
    )


def _manifest_store(*, versions: tuple[str, ...], default: str) -> dict[str, object]:
    """Return a store whose manifest names ``versions``, ``default`` the default."""
    manifest = None
    for version in versions:
        manifest = add_v2_worker(current=manifest, worker=_worker(version))
    store: dict[str, object] = {}
    write_v2_manifest(
        store=store, manifest=move_v2_default(current=manifest, version=default)
    )
    return store


def _app(name: str, state: str = "deployed") -> dict[str, object]:
    """Return one entry as ``modal app list --json`` prints it."""
    return {
        "app_id": f"ap-{name or 'unnamed'}",
        "description": name,
        "state": state,
        "tasks": "0",
        "created_at": "2026-12-03 10:00:00+00:00",
        "stopped_at": None,
    }


def _app_list(*entries: dict[str, object]) -> str:
    return json.dumps(list(entries), indent=2)


class FakeModal:
    """The manifest Dict, ``modal app list`` and Modal functions, recording each use."""

    def __init__(
        self,
        *,
        store: dict[str, object] | None,
        app_list: str,
        missing: frozenset[tuple[str, str]] = frozenset(),
        missing_at_lookup: frozenset[tuple[str, str]] = frozenset(),
        failing: frozenset[tuple[str, str]] = frozenset(),
    ) -> None:
        self.store = store
        self.app_list = app_list
        self.missing = missing
        self.missing_at_lookup = missing_at_lookup
        self.failing = failing
        self.manifests_opened: list[tuple[str, str]] = []
        self.app_lists: list[str] = []
        self.lookups: list[tuple[str, str, str]] = []
        self.updates: list[tuple[str, str, str, dict[str, object]]] = []

    def open_manifest(self, manifest_name: str, environment: str):
        self.manifests_opened.append((manifest_name, environment))
        if self.store is None:
            msg = "the manifest Dict could not be read"
            raise RuntimeError(msg)
        return self.store

    def list_apps(self, environment: str) -> str:
        self.app_lists.append(environment)
        return self.app_list

    def lookup(self, application_name: str, function_name: str, environment: str):
        self.lookups.append((application_name, function_name, environment))
        if (application_name, function_name) in self.missing_at_lookup:
            msg = f"Function '{application_name}.{function_name}' not found"
            raise NotFoundError(msg)

        def update_autoscaler(**settings: object) -> None:
            self.updates.append(
                (application_name, function_name, environment, settings)
            )
            if (application_name, function_name) in self.missing:
                msg = f"Function '{application_name}.{function_name}' not found"
                raise NotFoundError(msg)
            if (application_name, function_name) in self.failing:
                msg = "the autoscaler update was refused"
                raise RuntimeError(msg)

        return SimpleNamespace(update_autoscaler=update_autoscaler)

    def lowered(self) -> list[tuple[str, str]]:
        """Return each function whose update set the minimum to 0 and succeeded."""
        return [
            (application_name, function_name)
            for application_name, function_name, _environment, settings in self.updates
            if settings == {"min_containers": 0}
            and (application_name, function_name) not in self.missing | self.failing
        ]


def _run(fake: FakeModal, environment: str = "main", **overrides) -> int:
    return lowering.lower_replaced_household_containers(
        environment=environment,
        manifest_name=overrides.pop("manifest_name", V2_VERSION_MANIFEST_NAME),
        open_manifest=fake.open_manifest,
        list_apps=fake.list_apps,
        lookup=fake.lookup,
        **overrides,
    )


def _both_functions(*versions: str) -> list[tuple[str, str]]:
    return [
        (v2_application_name(version), function_name)
        for version in versions
        for function_name in HOUSEHOLD_FUNCTIONS
    ]


def test_the_household_functions_are_both_countries():
    assert lowering.HOUSEHOLD_FUNCTION_NAMES == HOUSEHOLD_FUNCTIONS


def test_every_replaced_v2_app_stops_keeping_household_containers(capsys):
    fake = FakeModal(
        store=_manifest_store(versions=(OLDEST, OLDER, NEWEST), default=NEWEST),
        app_list=_app_list(
            _app(v2_application_name(NEWEST)),
            _app(v2_application_name(OLDER)),
            _app(v2_application_name(OLDEST)),
        ),
    )

    assert _run(fake) == 0

    # Only the minimum changes, to 0, in the deploy's Modal environment;
    # oldest first, so a run's output reads the same each time.
    assert fake.updates == [
        (application_name, function_name, "main", {"min_containers": 0})
        for application_name, function_name in _both_functions(OLDEST, OLDER)
    ]
    output = capsys.readouterr().out
    assert f"kept: {v2_application_name(NEWEST)}, the v2 default" in output
    for application_name, function_name in _both_functions(OLDEST, OLDER):
        assert f"lowered: {application_name}.{function_name}" in output


DEFAULT_APPLICATION = v2_application_name(PRERELEASE)


@pytest.mark.parametrize(
    "default_names",
    [
        [DEFAULT_APPLICATION],
        [DEFAULT_APPLICATION, DEFAULT_APPLICATION],
        [DEFAULT_APPLICATION.replace("rc1", "RC1")],
        [DEFAULT_APPLICATION, DEFAULT_APPLICATION.replace("rc1", "Rc1")],
    ],
    ids=["listed-once", "listed-twice", "other-letter-case", "both-letter-cases"],
)
def test_the_default_app_is_never_lowered(default_names):
    fake = FakeModal(
        store=_manifest_store(versions=(OLDER, PRERELEASE), default=PRERELEASE),
        app_list=_app_list(
            *(_app(name) for name in default_names), _app(v2_application_name(OLDER))
        ),
    )

    assert _run(fake) == 0

    assert fake.lowered() == _both_functions(OLDER)
    assert not [
        lookup
        for lookup in fake.lookups
        if lookup[0].casefold() == DEFAULT_APPLICATION.casefold()
    ]


def test_the_default_is_read_from_the_stored_manifest():
    """An older default, as a deploy of an older version leaves it, is kept."""
    fake = FakeModal(
        store=_manifest_store(versions=(OLDER, NEWEST), default=OLDER),
        app_list=_app_list(
            _app(v2_application_name(NEWEST)), _app(v2_application_name(OLDER))
        ),
    )

    assert _run(fake) == 0

    assert fake.lowered() == _both_functions(NEWEST)
    assert fake.manifests_opened == [(V2_VERSION_MANIFEST_NAME, "main")]


def test_a_v2_app_the_manifest_does_not_name_is_lowered():
    """An app whose deploy failed before the manifest named it keeps nothing."""
    fake = FakeModal(
        store=_manifest_store(versions=(OLDER,), default=OLDER),
        app_list=_app_list(
            _app(v2_application_name(OLDER)), _app(v2_application_name(NEWEST))
        ),
    )

    assert _run(fake) == 0

    assert fake.lowered() == _both_functions(NEWEST)


@pytest.mark.parametrize(
    "application_name",
    [
        "policyengine-simulation-py6-20-4",
        "policyengine-simulation-run-sweep",
        "policyengine-simulation-runtime-estimates",
        "policyengine-simulation-v2-image-smoke",
        "policyengine-stage12-cache-precompute",
        "policyengine-simulation-executor-smoke",
        "policyengine-simulation-v2-py",
        "policyengine-simulation-v2-py-6-20-4",
        "policyengine-simulation-v2-py6.20.4",
        "copy-of-policyengine-simulation-v2-py6-20-4",
        "",
    ],
)
def test_only_v2_worker_apps_are_touched(application_name):
    fake = FakeModal(
        store=_manifest_store(versions=(OLDER, NEWEST), default=NEWEST),
        app_list=_app_list(
            _app(v2_application_name(NEWEST)),
            _app(application_name),
            _app(v2_application_name(OLDER)),
        ),
    )

    assert _run(fake) == 0

    # The replaced v2 app beside it is still lowered.
    assert fake.lowered() == _both_functions(OLDER)
    assert {lookup[0] for lookup in fake.lookups} == {v2_application_name(OLDER)}


@pytest.mark.parametrize(
    "state",
    [
        "stopped",
        "stopping...",
        "ephemeral",
        "ephemeral (detached)",
        "initializing...",
        "disabled",
        "unknown",
    ],
)
def test_only_deployed_apps_are_lowered(state):
    fake = FakeModal(
        store=_manifest_store(versions=(NEWEST,), default=NEWEST),
        app_list=_app_list(
            _app(v2_application_name(NEWEST)),
            _app(v2_application_name(OLDER), state=state),
            _app(v2_application_name(OLDEST)),
        ),
    )

    assert _run(fake) == 0

    assert fake.lowered() == _both_functions(OLDEST)


def test_an_app_listed_as_stopped_and_deployed_is_lowered_once():
    fake = FakeModal(
        store=_manifest_store(versions=(NEWEST,), default=NEWEST),
        app_list=_app_list(
            _app(v2_application_name(NEWEST)),
            _app(v2_application_name(OLDER), state="stopped"),
            _app(v2_application_name(OLDER)),
            _app(v2_application_name(OLDER)),
        ),
    )

    assert _run(fake) == 0

    assert fake.lowered() == _both_functions(OLDER)


@pytest.mark.parametrize("environment", ["main", "staging"])
def test_the_run_reads_and_changes_only_its_own_modal_environment(environment):
    fake = FakeModal(
        store=_manifest_store(versions=(OLDER, NEWEST), default=NEWEST),
        app_list=_app_list(
            _app(v2_application_name(NEWEST)), _app(v2_application_name(OLDER))
        ),
    )

    assert _run(fake, environment=environment) == 0

    assert fake.manifests_opened == [(V2_VERSION_MANIFEST_NAME, environment)]
    assert fake.app_lists == [environment]
    assert {lookup[2] for lookup in fake.lookups} == {environment}
    assert {update[2] for update in fake.updates} == {environment}


def test_with_no_replaced_app_nothing_changes(capsys):
    fake = FakeModal(
        store=_manifest_store(versions=(NEWEST,), default=NEWEST),
        app_list=_app_list(_app(v2_application_name(NEWEST))),
    )

    assert _run(fake) == 0

    assert fake.lookups == []
    assert "no replaced v2 app is deployed" in capsys.readouterr().out


@pytest.mark.parametrize("where", ["lookup", "update"])
def test_an_app_without_household_functions_is_skipped(where, capsys):
    """Apps deployed before the household functions existed have none to lower."""
    oldest_functions = frozenset(_both_functions(OLDEST))
    fake = FakeModal(
        store=_manifest_store(versions=(OLDEST, OLDER, NEWEST), default=NEWEST),
        app_list=_app_list(
            _app(v2_application_name(NEWEST)),
            _app(v2_application_name(OLDER)),
            _app(v2_application_name(OLDEST)),
        ),
        missing=oldest_functions if where == "update" else frozenset(),
        missing_at_lookup=oldest_functions if where == "lookup" else frozenset(),
    )

    assert _run(fake) == 0

    assert fake.lowered() == _both_functions(OLDER)
    output = capsys.readouterr().out
    for application_name, function_name in _both_functions(OLDEST):
        assert f"no such function: {application_name}.{function_name}" in output


def test_a_failed_update_fails_the_run_after_every_other_function_is_tried(capsys):
    failed = (v2_application_name(OLDEST), "calculate_household_us")
    fake = FakeModal(
        store=_manifest_store(versions=(OLDEST, OLDER, NEWEST), default=NEWEST),
        app_list=_app_list(
            _app(v2_application_name(NEWEST)),
            _app(v2_application_name(OLDER)),
            _app(v2_application_name(OLDEST)),
        ),
        failing=frozenset({failed}),
    )

    assert _run(fake) == 1

    # Every other function is still lowered.
    assert fake.lowered() == [
        function for function in _both_functions(OLDEST, OLDER) if function != failed
    ]
    output = capsys.readouterr().out
    assert (
        f"failed: {failed[0]}.{failed[1]}: "
        "RuntimeError: the autoscaler update was refused"
    ) in output
    assert (
        f"1 household function still keeps its containers: {failed[0]}.{failed[1]}"
    ) in output


@pytest.mark.parametrize(
    "store",
    [
        None,
        {},
        {"active-schema-2-with-local-area-reports": {"schema_version": "not one"}},
    ],
    ids=["unreadable", "never-published", "invalid"],
)
def test_without_a_valid_manifest_nothing_is_listed_or_lowered(store):
    fake = FakeModal(
        store=store,
        app_list=_app_list(
            _app(v2_application_name(NEWEST)), _app(v2_application_name(OLDER))
        ),
    )

    with pytest.raises(lowering.HouseholdContainerLoweringError):
        _run(fake)

    assert fake.app_lists == []
    assert fake.lookups == []


@pytest.mark.parametrize(
    "app_list",
    [
        "",
        "Apps in environment 'main'",
        json.dumps({"description": "policyengine-simulation-v2-py6-20-4"}),
        json.dumps([["policyengine-simulation-v2-py6-20-4", "deployed"]]),
        json.dumps([{"state": "deployed"}]),
        json.dumps([{"description": "policyengine-simulation-v2-py6-20-4"}]),
        json.dumps([{"description": None, "state": "deployed"}]),
    ],
    ids=[
        "empty",
        "not-json",
        "not-a-list",
        "entry-not-an-object",
        "no-name",
        "no-state",
        "name-not-text",
    ],
)
def test_an_unreadable_app_list_lowers_nothing(app_list):
    fake = FakeModal(
        store=_manifest_store(versions=(OLDER, NEWEST), default=NEWEST),
        app_list=app_list,
    )

    with pytest.raises(lowering.HouseholdContainerLoweringError):
        _run(fake)

    assert fake.lookups == []


@pytest.mark.parametrize(
    "manifest_name", ["", "simulation-api-routing-state"], ids=["empty", "v1"]
)
def test_the_v1_routing_state_is_never_read_as_the_manifest(manifest_name):
    fake = FakeModal(
        store=_manifest_store(versions=(NEWEST,), default=NEWEST),
        app_list=_app_list(_app(v2_application_name(NEWEST))),
    )

    with pytest.raises(ValueError, match="manifest"):
        _run(fake, manifest_name=manifest_name)

    assert fake.manifests_opened == []
    assert fake.lookups == []


class FakeCompletedProcess:
    def __init__(self, returncode: int, stdout: str = "", stderr: str = "") -> None:
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


def test_the_app_list_comes_from_modal_app_list_as_json(monkeypatch):
    monkeypatch.setenv("FORCE_COLOR", "1")
    monkeypatch.setenv("TTY_COMPATIBLE", "1")
    monkeypatch.setenv("MODAL_TOKEN_ID", "token-id")
    calls: list[tuple[list[str], dict[str, object]]] = []

    def run(command: list[str], **options: object) -> FakeCompletedProcess:
        calls.append((command, options))
        return FakeCompletedProcess(0, stdout="[]\n")

    assert lowering.list_applications("staging", run=run) == "[]\n"

    ((command, options),) = calls
    # The Modal client this interpreter runs, so the same release as the
    # autoscaler updates.
    # Isolated (-I), so neither the working directory nor PYTHONPATH can put
    # this project's src/modal in place of the Modal client.
    assert command == [
        sys.executable,
        "-I",
        "-m",
        "modal",
        "app",
        "list",
        "--env",
        "staging",
        "--json",
    ]
    assert options["capture_output"] is True
    assert options["text"] is True
    assert options["check"] is False
    # Plain JSON, without colour codes, whatever the runner's settings; the
    # Modal credentials still reach the command.
    environment = options["env"]
    assert isinstance(environment, dict)
    assert environment["NO_COLOR"] == "1"
    assert "FORCE_COLOR" not in environment
    assert "TTY_COMPATIBLE" not in environment
    assert environment["MODAL_TOKEN_ID"] == "token-id"


def test_a_failed_modal_app_list_is_an_error():
    def run(command: list[str], **options: object) -> FakeCompletedProcess:
        return FakeCompletedProcess(1, stdout="", stderr="Token missing\n")

    with pytest.raises(
        lowering.HouseholdContainerLoweringError,
        match=r"modal app list exited with status 1: Token missing",
    ):
        lowering.list_applications("main", run=run)


def test_the_real_app_list_command_is_runnable():
    """``python -I -m modal`` runs this environment's Modal client."""
    completed = subprocess.run(
        [sys.executable, "-I", "-m", "modal", "app", "list", "--help"],
        capture_output=True,
        text=True,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr
    assert "--json" in completed.stdout
    assert "--env" in completed.stdout


def test_modal_functions_are_looked_up_in_the_given_environment(monkeypatch):
    looked_up: list[tuple[tuple[object, ...], dict[str, object]]] = []

    def from_name(*args: object, **kwargs: object) -> str:
        looked_up.append((args, kwargs))
        return "function"

    monkeypatch.setattr(lowering.modal.Function, "from_name", from_name)

    assert (
        lowering.modal_function(
            "policyengine-simulation-v2-py6-20-4", "calculate_household_us", "main"
        )
        == "function"
    )
    assert looked_up == [
        (
            ("policyengine-simulation-v2-py6-20-4", "calculate_household_us"),
            {"environment_name": "main"},
        )
    ]


def test_the_manifest_is_opened_without_creating_it(monkeypatch):
    opened: list[tuple[tuple[object, ...], dict[str, object]]] = []

    def from_name(*args: object, **kwargs: object) -> dict[str, object]:
        opened.append((args, kwargs))
        return {}

    monkeypatch.setattr(lowering.modal.Dict, "from_name", from_name)

    assert lowering.open_manifest(V2_VERSION_MANIFEST_NAME, "main") == {}
    assert opened == [
        (
            (V2_VERSION_MANIFEST_NAME,),
            {"environment_name": "main", "create_if_missing": False},
        )
    ]


def test_main_runs_with_the_arguments_the_workflow_passes():
    fake = FakeModal(
        store=_manifest_store(versions=(OLDER, NEWEST), default=NEWEST),
        app_list=_app_list(
            _app(v2_application_name(NEWEST)), _app(v2_application_name(OLDER))
        ),
    )

    result = lowering.main(
        ["--environment", "main", "--manifest-name", V2_VERSION_MANIFEST_NAME],
        open_manifest=fake.open_manifest,
        list_apps=fake.list_apps,
        lookup=fake.lookup,
    )

    assert result == 0
    assert fake.lowered() == _both_functions(OLDER)


@pytest.mark.parametrize(
    "arguments",
    [
        [],
        ["--environment", "main"],
        ["--manifest-name", V2_VERSION_MANIFEST_NAME],
        ["--environment", "", "--manifest-name", V2_VERSION_MANIFEST_NAME],
        ["--environment", "  ", "--manifest-name", V2_VERSION_MANIFEST_NAME],
    ],
    ids=[
        "nothing",
        "no-manifest-name",
        "no-environment",
        "empty-environment",
        "blank-environment",
    ],
)
def test_main_refuses_a_missing_environment_or_manifest_name(arguments):
    fake = FakeModal(store=None, app_list="[]")

    with pytest.raises(SystemExit) as exited:
        lowering.main(
            arguments,
            open_manifest=fake.open_manifest,
            list_apps=fake.list_apps,
            lookup=fake.lookup,
        )

    assert exited.value.code == 2
    assert fake.manifests_opened == []
