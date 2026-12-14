"""Tests for the script that keeps household containers in two versions' apps.

A production deploy keeps one container running for each household function
of the v2 app it deploys, and every .py version's app stays deployed. Once
the deploy has moved the v2 manifest's default, the script sets the default's
household functions to the environment's minimum, in case an earlier run set
them to 0, leaves the app of the version before the default as it is, since
API v1 is on that version until it is upgraded, and sets the minimum to 0 on
the household functions of every other deployed v2 app in the environment.
Each test runs it against a manifest store held in memory, the JSON
``modal app list --json`` prints, and fake Modal functions that record each
``autoscaler.update`` call, so no test reaches Modal.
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
# The classes whose methods have the household functions' names, in the
# same order; apps deployed before them have only the functions.
HOUSEHOLD_CLASSES = ("HouseholdWorkerUS", "HouseholdWorkerUK")
OLDEST = "6.19.0"
OLDER = "6.20.4"
# The version before the default, whose app the script leaves alone.
PREVIOUS = "6.20.10"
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
            Cls=SimpleNamespace(from_name=None),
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

    def __init__(  # noqa: PLR0913  # one keyword for each Modal answer a test sets
        self,
        *,
        store: dict[str, object] | None,
        app_list: str,
        missing: frozenset[tuple[str, str]] = frozenset(),
        missing_at_lookup: frozenset[tuple[str, str]] = frozenset(),
        failing: frozenset[tuple[str, str]] = frozenset(),
        returned_minimums: dict[tuple[str, str], int | None] | None = None,
        classes: frozenset[tuple[str, str]] = frozenset(),
        failing_classes: frozenset[tuple[str, str]] = frozenset(),
    ) -> None:
        self.store = store
        self.app_list = app_list
        self.missing = missing
        self.missing_at_lookup = missing_at_lookup
        self.failing = failing
        # The minimum Modal reports after an update, where it isn't the one
        # requested.
        self.returned_minimums = returned_minimums or {}
        self.manifests_opened: list[tuple[str, str]] = []
        self.app_lists: list[str] = []
        self.lookups: list[tuple[str, str, str]] = []
        self.updates: list[tuple[str, str, str, dict[str, object]]] = []
        # Each update Modal accepted: the function and the minimum it reported.
        self.applied: list[tuple[str, str, int | None]] = []
        # The household classes each app defines: none unless a test says so,
        # as in apps deployed before them.
        self.classes = classes
        self.failing_classes = failing_classes
        self.class_lookups: list[tuple[str, str, str]] = []
        self.class_updates: list[tuple[str, str, str, dict[str, object]]] = []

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

        def update(**settings: object) -> SimpleNamespace:
            """Stand in for ``Function.autoscaler.update``."""
            self.updates.append(
                (application_name, function_name, environment, settings)
            )
            function = (application_name, function_name)
            if function in self.missing:
                msg = f"Function '{application_name}.{function_name}' not found"
                raise NotFoundError(msg)
            if function in self.failing:
                msg = "the autoscaler update was refused"
                raise RuntimeError(msg)
            minimum = self.returned_minimums.get(function, settings["min_containers"])
            self.applied.append((application_name, function_name, minimum))
            # Modal's FunctionAutoscalerSettings after the update.
            return SimpleNamespace(
                min_containers=minimum,
                max_containers=20,
                scaledown_window=600,
                buffer_containers=None,
            )

        # Only the current API: the deprecated update_autoscaler is absent.
        return SimpleNamespace(autoscaler=SimpleNamespace(update=update))

    def class_lookup(self, application_name: str, class_name: str, environment: str):
        """Stand in for an instance of ``modal.Cls.from_name``'s class.

        As in Modal, the class is found only when it is used, so a class the
        app doesn't define raises NotFoundError from the update.
        """
        self.class_lookups.append((application_name, class_name, environment))

        def update_autoscaler(**settings: object) -> SimpleNamespace:
            """Stand in for ``Obj.update_autoscaler``."""
            self.class_updates.append(
                (application_name, class_name, environment, settings)
            )
            household_class = (application_name, class_name)
            if household_class not in self.classes:
                msg = f"Class '{application_name}.{class_name}' not found"
                raise NotFoundError(msg)
            if household_class in self.failing_classes:
                msg = "the autoscaler update was refused"
                raise RuntimeError(msg)
            return SimpleNamespace(
                min_containers=settings["min_containers"],
                max_containers=20,
                scaledown_window=600,
                buffer_containers=None,
            )

        return SimpleNamespace(update_autoscaler=update_autoscaler)

    def classes_set_on(self, application_name: str) -> list[tuple[str, dict]]:
        """Return each update requested for ``application_name``'s classes."""
        return [
            (class_name, settings)
            for name, class_name, _environment, settings in self.class_updates
            if name == application_name
        ]

    def lowered(self) -> list[tuple[str, str]]:
        """Return each function whose update Modal reports left a minimum of 0."""
        return [
            (application_name, function_name)
            for application_name, function_name, minimum in self.applied
            if not minimum
        ]

    def set_on(self, application_name: str) -> list[tuple[str, dict[str, object]]]:
        """Return each update requested for ``application_name``'s functions."""
        return [
            (function_name, settings)
            for name, function_name, _environment, settings in self.updates
            if name == application_name
        ]


def _run(fake: FakeModal, environment: str = "main", **overrides) -> int:
    return lowering.lower_replaced_household_containers(
        environment=environment,
        manifest_name=overrides.pop("manifest_name", V2_VERSION_MANIFEST_NAME),
        # Production's minimum unless a test gives another.
        default_min_containers=overrides.pop("default_min_containers", 1),
        open_manifest=fake.open_manifest,
        list_apps=fake.list_apps,
        lookup=fake.lookup,
        class_lookup=fake.class_lookup,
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
        store=_manifest_store(
            versions=(OLDEST, OLDER, PREVIOUS, NEWEST), default=NEWEST
        ),
        app_list=_app_list(
            _app(v2_application_name(NEWEST)),
            _app(v2_application_name(OLDER)),
            _app(v2_application_name(OLDEST)),
        ),
    )

    assert _run(fake) == 0

    # Only the minimum changes, in the deploy's Modal environment: first the
    # default's functions, to the environment's minimum, then each replaced
    # app's, to 0, oldest first, so a run's output reads the same each time.
    assert fake.updates == [
        (application_name, function_name, "main", {"min_containers": 1})
        for application_name, function_name in _both_functions(NEWEST)
    ] + [
        (application_name, function_name, "main", {"min_containers": 0})
        for application_name, function_name in _both_functions(OLDEST, OLDER)
    ]
    output = capsys.readouterr().out
    assert f"the v2 default: {v2_application_name(NEWEST)}" in output
    for application_name, function_name in _both_functions(NEWEST):
        assert f"set: {application_name}.{function_name}: minimum 1" in output
    for application_name, function_name in _both_functions(OLDEST, OLDER):
        assert f"lowered: {application_name}.{function_name}" in output


@pytest.mark.parametrize(
    "listed_name",
    [
        v2_application_name(PRERELEASE),
        v2_application_name(PRERELEASE).replace("rc1", "RC1"),
    ],
    ids=["its name", "another letter case"],
)
def test_a_deploy_changes_nothing_for_the_version_api_v1_is_on(listed_name, capsys):
    """API v1 stays on the version before the default until it is upgraded.

    As in API v1, whose deployment steps touch no older version's app, its
    household containers keep running.
    """
    deployed = "6.22.0"
    fake = FakeModal(
        store=_manifest_store(versions=(OLDER, PRERELEASE, deployed), default=deployed),
        app_list=_app_list(
            _app(v2_application_name(deployed)),
            _app(listed_name),
            _app(v2_application_name(OLDER)),
        ),
        classes=_both_classes(OLDER, PRERELEASE, deployed),
    )

    assert _run(fake) == 0

    changed = {lookup[0] for lookup in (*fake.lookups, *fake.class_lookups)}
    assert changed == {v2_application_name(deployed), v2_application_name(OLDER)}
    assert fake.classes_set_on(v2_application_name(deployed)) == [
        (class_name, {"min_containers": 1}) for class_name in HOUSEHOLD_CLASSES
    ]
    assert (
        "the version before the default, left as it is: "
        f"{v2_application_name(PRERELEASE)}"
    ) in capsys.readouterr().out


def test_the_version_before_the_default_is_lowered_once_another_takes_its_place():
    fake = FakeModal(
        store=_manifest_store(
            versions=(PREVIOUS, NEWEST, PRERELEASE), default=PRERELEASE
        ),
        app_list=_app_list(
            *(
                _app(v2_application_name(version))
                for version in (PREVIOUS, NEWEST, PRERELEASE)
            )
        ),
        classes=_both_classes(PREVIOUS, NEWEST, PRERELEASE),
    )
    assert _run(fake) == 0

    assert fake.classes_set_on(v2_application_name(NEWEST)) == []
    assert fake.classes_set_on(v2_application_name(PREVIOUS)) == [
        (class_name, {"min_containers": 0}) for class_name in HOUSEHOLD_CLASSES
    ]


def test_a_default_an_earlier_run_lowered_gets_its_containers_back():
    """Re-running a deployment's failed jobs can make a lowered app the default.

    A later deployment's run set that app's functions to 0, and the rerun
    doesn't deploy it again, so the script sets them back.
    """
    fake = FakeModal(
        store=_manifest_store(versions=(OLDER, PREVIOUS, NEWEST), default=NEWEST),
        app_list=_app_list(
            _app(v2_application_name(OLDER)), _app(v2_application_name(NEWEST))
        ),
    )

    assert _run(fake) == 0

    assert fake.set_on(v2_application_name(NEWEST)) == [
        (function_name, {"min_containers": 1}) for function_name in HOUSEHOLD_FUNCTIONS
    ]
    assert [
        (application_name, function_name)
        for application_name, function_name, minimum in fake.applied
        if minimum == 1
    ] == _both_functions(NEWEST)


def test_staging_sets_the_default_to_its_own_minimum():
    fake = FakeModal(
        store=_manifest_store(versions=(OLDER, PREVIOUS, NEWEST), default=NEWEST),
        app_list=_app_list(
            _app(v2_application_name(NEWEST)), _app(v2_application_name(OLDER))
        ),
    )

    assert _run(fake, environment="staging", default_min_containers=0) == 0

    assert fake.set_on(v2_application_name(NEWEST)) == [
        (function_name, {"min_containers": 0}) for function_name in HOUSEHOLD_FUNCTIONS
    ]
    assert fake.lowered() == _both_functions(NEWEST, OLDER)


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
        store=_manifest_store(
            versions=(OLDER, PREVIOUS, PRERELEASE), default=PRERELEASE
        ),
        app_list=_app_list(
            *(_app(name) for name in default_names), _app(v2_application_name(OLDER))
        ),
    )

    assert _run(fake) == 0

    assert fake.lowered() == _both_functions(OLDER)
    # The default's functions get only the environment's minimum, under the
    # name the manifest gives its app.
    assert [
        lookup
        for lookup in fake.lookups
        if lookup[0].casefold() == DEFAULT_APPLICATION.casefold()
    ] == [
        (DEFAULT_APPLICATION, function_name, "main")
        for function_name in HOUSEHOLD_FUNCTIONS
    ]
    assert fake.set_on(DEFAULT_APPLICATION) == [
        (function_name, {"min_containers": 1}) for function_name in HOUSEHOLD_FUNCTIONS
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
        store=_manifest_store(versions=(OLDER, PREVIOUS, NEWEST), default=NEWEST),
        app_list=_app_list(
            _app(v2_application_name(NEWEST)),
            _app(application_name),
            _app(v2_application_name(OLDER)),
        ),
    )

    assert _run(fake) == 0

    # The replaced v2 app beside it is still lowered.
    assert fake.lowered() == _both_functions(OLDER)
    assert {lookup[0] for lookup in fake.lookups} == {
        v2_application_name(NEWEST),
        v2_application_name(OLDER),
    }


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
        store=_manifest_store(versions=(OLDER, PREVIOUS, NEWEST), default=NEWEST),
        app_list=_app_list(
            _app(v2_application_name(NEWEST)), _app(v2_application_name(OLDER))
        ),
    )

    assert _run(fake, environment=environment) == 0

    assert fake.manifests_opened == [(V2_VERSION_MANIFEST_NAME, environment)]
    assert fake.app_lists == [environment]
    assert {lookup[2] for lookup in fake.lookups} == {environment}
    assert {update[2] for update in fake.updates} == {environment}


def test_with_no_replaced_app_only_the_default_is_set(capsys):
    fake = FakeModal(
        store=_manifest_store(versions=(NEWEST,), default=NEWEST),
        app_list=_app_list(_app(v2_application_name(NEWEST))),
    )

    assert _run(fake) == 0

    assert fake.updates == [
        (v2_application_name(NEWEST), function_name, "main", {"min_containers": 1})
        for function_name in HOUSEHOLD_FUNCTIONS
    ]
    assert "no replaced v2 app is deployed" in capsys.readouterr().out


@pytest.mark.parametrize("where", ["lookup", "update"])
def test_an_app_without_household_functions_is_skipped(where, capsys):
    """Apps deployed before the household functions existed have none to lower."""
    oldest_functions = frozenset(_both_functions(OLDEST))
    fake = FakeModal(
        store=_manifest_store(
            versions=(OLDEST, OLDER, PREVIOUS, NEWEST), default=NEWEST
        ),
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
        store=_manifest_store(
            versions=(OLDEST, OLDER, PREVIOUS, NEWEST), default=NEWEST
        ),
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
        f"1 household class or function was not changed: {failed[0]}.{failed[1]}"
        in output
    )


@pytest.mark.parametrize("where", ["lookup", "update"])
def test_a_default_without_household_functions_fails_the_run(where, capsys):
    """A default with neither household classes nor functions keeps no containers."""
    default_functions = frozenset(_both_functions(NEWEST))
    fake = FakeModal(
        store=_manifest_store(versions=(OLDER, PREVIOUS, NEWEST), default=NEWEST),
        app_list=_app_list(
            _app(v2_application_name(NEWEST)), _app(v2_application_name(OLDER))
        ),
        missing=default_functions if where == "update" else frozenset(),
        missing_at_lookup=default_functions if where == "lookup" else frozenset(),
    )

    assert _run(fake) == 1

    # The replaced app is still lowered.
    assert fake.lowered() == _both_functions(OLDER)
    output = capsys.readouterr().out
    for application_name, function_name in _both_functions(NEWEST):
        assert (
            f"failed: {application_name}.{function_name}: NotFoundError: "
            f"Function '{application_name}.{function_name}' not found"
        ) in output
    assert "2 household classes or functions were not changed: " in output


def test_a_failed_update_of_the_default_fails_the_run(capsys):
    failed = (v2_application_name(NEWEST), "calculate_household_uk")
    fake = FakeModal(
        store=_manifest_store(versions=(OLDER, PREVIOUS, NEWEST), default=NEWEST),
        app_list=_app_list(
            _app(v2_application_name(NEWEST)), _app(v2_application_name(OLDER))
        ),
        failing=frozenset({failed}),
    )

    assert _run(fake) == 1

    assert fake.lowered() == _both_functions(OLDER)
    assert (
        f"1 household class or function was not changed: {failed[0]}.{failed[1]}"
        in (capsys.readouterr().out)
    )


@pytest.mark.parametrize(
    ("function", "returned", "requested"),
    [
        ((v2_application_name(OLDER), "calculate_household_us"), 1, 0),
        ((v2_application_name(NEWEST), "calculate_household_uk"), 0, 1),
        ((v2_application_name(NEWEST), "calculate_household_us"), None, 1),
    ],
    ids=["replaced-still-kept", "default-left-at-0", "default-without-minimum"],
)
def test_an_update_modal_reports_as_not_applied_fails_the_run(
    function, returned, requested, capsys
):
    fake = FakeModal(
        store=_manifest_store(versions=(OLDER, PREVIOUS, NEWEST), default=NEWEST),
        app_list=_app_list(
            _app(v2_application_name(NEWEST)), _app(v2_application_name(OLDER))
        ),
        returned_minimums={function: returned},
    )

    assert _run(fake) == 1

    output = capsys.readouterr().out
    assert (
        f"failed: {function[0]}.{function[1]}: Modal reports a minimum of "
        f"{returned or 0}, not {requested}"
    ) in output
    assert (
        f"1 household class or function was not changed: {function[0]}.{function[1]}"
        in (output)
    )


def test_modal_reporting_no_minimum_after_lowering_counts_as_0():
    """Modal's settings give None for a minimum it holds as unset, which is 0."""
    function = (v2_application_name(OLDER), "calculate_household_uk")
    fake = FakeModal(
        store=_manifest_store(versions=(OLDER, PREVIOUS, NEWEST), default=NEWEST),
        app_list=_app_list(
            _app(v2_application_name(NEWEST)), _app(v2_application_name(OLDER))
        ),
        returned_minimums={function: None},
    )

    assert _run(fake) == 0

    assert fake.lowered() == _both_functions(OLDER)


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
        store=_manifest_store(versions=(OLDER, PREVIOUS, NEWEST), default=NEWEST),
        app_list=app_list,
    )

    with pytest.raises(lowering.HouseholdContainerLoweringError):
        _run(fake)

    assert fake.lookups == []


@pytest.mark.parametrize(
    "default_entries",
    [
        [],
        [_app(v2_application_name(NEWEST), state="stopped")],
        # A state text other than the one this client prints, as a change of
        # the client's output would give.
        [_app(v2_application_name(NEWEST), state="Deployed")],
        [_app(v2_application_name(NEWEST), state="deployed (v2)")],
    ],
    ids=["not-listed", "listed-as-stopped", "other-letter-case", "other-text"],
)
def test_without_the_default_listed_as_deployed_nothing_changes(default_entries):
    """The default's app is deployed, so a list without it can't be trusted."""
    fake = FakeModal(
        store=_manifest_store(versions=(OLDER, PREVIOUS, NEWEST), default=NEWEST),
        app_list=_app_list(*default_entries, _app(v2_application_name(OLDER))),
    )

    with pytest.raises(
        lowering.HouseholdContainerLoweringError,
        match=f"does not list the v2 default's app {v2_application_name(NEWEST)}",
    ):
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
        store=_manifest_store(versions=(OLDER, PREVIOUS, NEWEST), default=NEWEST),
        app_list=_app_list(
            _app(v2_application_name(NEWEST)), _app(v2_application_name(OLDER))
        ),
    )

    result = lowering.main(
        [
            "--environment",
            "main",
            "--manifest-name",
            V2_VERSION_MANIFEST_NAME,
            "--default-min-containers",
            "1",
        ],
        open_manifest=fake.open_manifest,
        list_apps=fake.list_apps,
        lookup=fake.lookup,
        class_lookup=fake.class_lookup,
    )

    assert result == 0
    assert fake.set_on(v2_application_name(NEWEST)) == [
        (function_name, {"min_containers": 1}) for function_name in HOUSEHOLD_FUNCTIONS
    ]
    assert fake.lowered() == _both_functions(OLDER)


MANIFEST_ARGUMENTS = ["--manifest-name", V2_VERSION_MANIFEST_NAME]
MINIMUM_ARGUMENTS = ["--default-min-containers", "1"]


@pytest.mark.parametrize(
    "arguments",
    [
        [],
        ["--environment", "main", *MINIMUM_ARGUMENTS],
        [*MANIFEST_ARGUMENTS, *MINIMUM_ARGUMENTS],
        ["--environment", "", *MANIFEST_ARGUMENTS, *MINIMUM_ARGUMENTS],
        ["--environment", "  ", *MANIFEST_ARGUMENTS, *MINIMUM_ARGUMENTS],
        ["--environment", "main", *MANIFEST_ARGUMENTS],
        *(
            [
                "--environment",
                "main",
                *MANIFEST_ARGUMENTS,
                "--default-min-containers",
                value,
            ]
            for value in ("", "-1", "one", " 1", "1.0", "+1", "٢")
        ),
    ],
    ids=[
        "nothing",
        "no-manifest-name",
        "no-environment",
        "empty-environment",
        "blank-environment",
        "no-default-minimum",
        "empty-minimum",
        "negative-minimum",
        "minimum-not-a-number",
        "minimum-with-a-space",
        "minimum-not-whole",
        "minimum-with-a-sign",
        "minimum-in-other-digits",
    ],
)
def test_main_refuses_missing_or_invalid_arguments(arguments):
    fake = FakeModal(store=None, app_list="[]")

    with pytest.raises(SystemExit) as exited:
        lowering.main(
            arguments,
            open_manifest=fake.open_manifest,
            list_apps=fake.list_apps,
            lookup=fake.lookup,
            class_lookup=fake.class_lookup,
        )

    assert exited.value.code == 2
    assert fake.manifests_opened == []


def _both_classes(*versions: str) -> frozenset[tuple[str, str]]:
    return frozenset(
        (v2_application_name(version), class_name)
        for version in versions
        for class_name in HOUSEHOLD_CLASSES
    )


def test_the_defaults_household_classes_keep_its_containers(capsys):
    # The simulation service calls the classes, so the default's minimum
    # goes to them, and nothing is set on its functions.
    fake = FakeModal(
        store=_manifest_store(versions=(OLDER, PREVIOUS, NEWEST), default=NEWEST),
        app_list=_app_list(
            _app(v2_application_name(NEWEST)), _app(v2_application_name(OLDER))
        ),
        classes=_both_classes(NEWEST),
    )

    assert _run(fake) == 0

    assert fake.classes_set_on(v2_application_name(NEWEST)) == [
        (class_name, {"min_containers": 1}) for class_name in HOUSEHOLD_CLASSES
    ]
    assert fake.set_on(v2_application_name(NEWEST)) == []
    # The replaced app, deployed before the classes, has only its functions
    # lowered.
    assert fake.classes_set_on(v2_application_name(OLDER)) == [
        (class_name, {"min_containers": 0}) for class_name in HOUSEHOLD_CLASSES
    ]
    assert fake.lowered() == _both_functions(OLDER)
    assert {lookup[2] for lookup in fake.class_lookups} == {"main"}
    output = capsys.readouterr().out
    for class_name in HOUSEHOLD_CLASSES:
        assert f"set: {v2_application_name(NEWEST)}.{class_name}: minimum 1" in output
        assert f"no such class: {v2_application_name(OLDER)}.{class_name}" in output


def test_a_replaced_app_has_its_household_classes_and_functions_lowered(capsys):
    fake = FakeModal(
        store=_manifest_store(versions=(OLDER, PREVIOUS, NEWEST), default=NEWEST),
        app_list=_app_list(
            _app(v2_application_name(NEWEST)), _app(v2_application_name(OLDER))
        ),
        classes=_both_classes(OLDER, NEWEST),
    )

    assert _run(fake) == 0

    assert fake.classes_set_on(v2_application_name(OLDER)) == [
        (class_name, {"min_containers": 0}) for class_name in HOUSEHOLD_CLASSES
    ]
    # A replaced app's plain functions are lowered too: an app deployed
    # before the classes kept its containers there.
    assert fake.lowered() == _both_functions(OLDER)
    output = capsys.readouterr().out
    for class_name in HOUSEHOLD_CLASSES:
        assert f"lowered: {v2_application_name(OLDER)}.{class_name}" in output


def test_apps_with_household_classes_and_no_plain_functions_change_only_classes(
    capsys,
):
    # Every app deployed from this code has the classes and no plain household
    # functions: the default's classes are set, a replaced app's classes are
    # lowered, and its missing functions are reported without failing the run.
    fake = FakeModal(
        store=_manifest_store(versions=(OLDER, PREVIOUS, NEWEST), default=NEWEST),
        app_list=_app_list(
            _app(v2_application_name(NEWEST)), _app(v2_application_name(OLDER))
        ),
        classes=_both_classes(OLDER, NEWEST),
        missing=frozenset(_both_functions(OLDER, NEWEST)),
    )

    assert _run(fake) == 0

    assert fake.classes_set_on(v2_application_name(NEWEST)) == [
        (class_name, {"min_containers": 1}) for class_name in HOUSEHOLD_CLASSES
    ]
    assert fake.classes_set_on(v2_application_name(OLDER)) == [
        (class_name, {"min_containers": 0}) for class_name in HOUSEHOLD_CLASSES
    ]
    assert fake.set_on(v2_application_name(NEWEST)) == []
    assert fake.applied == []
    output = capsys.readouterr().out
    for function_name in HOUSEHOLD_FUNCTIONS:
        assert (
            f"no such function: {v2_application_name(OLDER)}.{function_name}" in output
        )


def test_a_default_without_household_classes_keeps_containers_in_its_functions(
    capsys,
):
    # A move by hand can make an app deployed before the classes the default.
    # The simulation service can't call its plain functions, but the script,
    # which only changes minimums, still reaches them by name.
    fake = FakeModal(
        store=_manifest_store(versions=(OLDER, NEWEST), default=OLDER),
        app_list=_app_list(
            _app(v2_application_name(NEWEST)), _app(v2_application_name(OLDER))
        ),
        classes=_both_classes(NEWEST),
    )

    assert _run(fake) == 0

    assert fake.set_on(v2_application_name(OLDER)) == [
        (function_name, {"min_containers": 1}) for function_name in HOUSEHOLD_FUNCTIONS
    ]
    assert fake.classes_set_on(v2_application_name(NEWEST)) == [
        (class_name, {"min_containers": 0}) for class_name in HOUSEHOLD_CLASSES
    ]
    assert fake.lowered() == _both_functions(NEWEST)
    output = capsys.readouterr().out
    for class_name, function_name in zip(
        HOUSEHOLD_CLASSES, HOUSEHOLD_FUNCTIONS, strict=True
    ):
        assert f"no such class: {v2_application_name(OLDER)}.{class_name}" in output
        assert f"set: {v2_application_name(OLDER)}.{function_name}: minimum 1" in output


def test_a_failed_class_update_of_the_default_fails_the_run(capsys):
    failed = (v2_application_name(NEWEST), "HouseholdWorkerUK")
    fake = FakeModal(
        store=_manifest_store(versions=(OLDER, PREVIOUS, NEWEST), default=NEWEST),
        app_list=_app_list(
            _app(v2_application_name(NEWEST)), _app(v2_application_name(OLDER))
        ),
        classes=_both_classes(NEWEST),
        failing_classes=frozenset({failed}),
    )

    assert _run(fake) == 1

    # Only a class the app doesn't define falls back to its function.
    assert fake.set_on(v2_application_name(NEWEST)) == []
    assert fake.lowered() == _both_functions(OLDER)
    output = capsys.readouterr().out
    assert (
        f"failed: {failed[0]}.{failed[1]}: "
        "RuntimeError: the autoscaler update was refused"
    ) in output
    assert (
        f"1 household class or function was not changed: {failed[0]}.{failed[1]}"
        in output
    )


def test_modal_classes_are_looked_up_in_the_given_environment(monkeypatch):
    looked_up: list[tuple[tuple[object, ...], dict[str, object]]] = []

    def from_name(*args: object, **kwargs: object):
        looked_up.append((args, kwargs))
        return lambda: "an instance of the class"

    monkeypatch.setattr(lowering.modal.Cls, "from_name", from_name)

    assert (
        lowering.modal_class(
            "policyengine-simulation-v2-py6-20-4", "HouseholdWorkerUS", "main"
        )
        == "an instance of the class"
    )
    assert looked_up == [
        (
            ("policyengine-simulation-v2-py6-20-4", "HouseholdWorkerUS"),
            {"environment_name": "main"},
        )
    ]


def test_a_household_function_without_a_class_is_set_on_the_default(monkeypatch):
    # A country whose household calculation has no class yet keeps its
    # function's containers in the default, instead of stopping the run.
    monkeypatch.setattr(
        lowering,
        "HOUSEHOLD_CLASS_BY_FUNCTION",
        {"calculate_household_us": "HouseholdWorkerUS"},
    )
    fake = FakeModal(
        store=_manifest_store(versions=(OLDER, PREVIOUS, NEWEST), default=NEWEST),
        app_list=_app_list(
            _app(v2_application_name(NEWEST)), _app(v2_application_name(OLDER))
        ),
        classes=_both_classes(NEWEST),
    )

    assert _run(fake) == 0

    assert fake.classes_set_on(v2_application_name(NEWEST)) == [
        ("HouseholdWorkerUS", {"min_containers": 1})
    ]
    assert fake.set_on(v2_application_name(NEWEST)) == [
        ("calculate_household_uk", {"min_containers": 1})
    ]
    assert fake.lowered() == _both_functions(OLDER)
