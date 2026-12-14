"""Finding a v2 worker's household function for a country."""

from __future__ import annotations

import dataclasses
from types import SimpleNamespace
from uuid import UUID

import modal
import pytest
from household_fixtures import (
    BUNDLE_MANIFEST_SHA256,
    NO_VERSIONS,
    POLICYENGINE_VERSION,
    household_worker_version,
    manifest_store,
)
from policyengine_simulation_contract.stage12_manifest import v2_application_name
from policyengine_simulation_entry import household_workers
from policyengine_simulation_entry.household_workers import (
    HouseholdFunctionUnavailableError,
    ManifestHouseholdWorkers,
    ModalHouseholdFunctionCaller,
    VersionManifestUnavailableError,
)
from policyengine_simulation_entry.requested_versions import (
    RequestedVersions,
    RequestedVersionsRefusedError,
)


def test_the_default_workers_household_function_and_bundle_are_used() -> None:
    workers = ManifestHouseholdWorkers(manifest_store(household_worker_version()))

    worker = workers.worker("uk", NO_VERSIONS)

    assert worker.application_name == v2_application_name(POLICYENGINE_VERSION)
    assert worker.function_name == "calculate_household_uk"
    assert worker.bundle.policyengine_version == POLICYENGINE_VERSION
    assert worker.bundle.core_package_version == "3.33.3"
    assert worker.bundle.country_package_name == "policyengine-uk"
    assert worker.bundle.country_package_version == "2.174.1"
    assert worker.bundle.bundle_manifest_sha256 == BUNDLE_MANIFEST_SHA256


def test_a_newer_worker_is_not_used_until_it_is_the_default() -> None:
    """A deployment adds its worker before its checks and moves the default after."""
    workers = ManifestHouseholdWorkers(
        manifest_store(
            household_worker_version("6.17.1"), household_worker_version("6.18.0")
        )
    )

    assert workers.worker("us", NO_VERSIONS).bundle.policyengine_version == "6.17.1"


def test_moving_the_default_does_not_change_a_named_versions_worker() -> None:
    """API v1's requests stay on the version they name when a newer one deploys."""
    api_v1s = household_worker_version("6.17.1")
    newer = household_worker_version("6.18.0")
    named = RequestedVersions(
        policyengine_version="6.17.1", country_package_version="2.2.1"
    )

    before, after = (
        ManifestHouseholdWorkers(manifest_store(*deployed)).worker("us", named)
        for deployed in ((api_v1s, newer), (newer, api_v1s))
    )

    assert before == after
    assert after.application_name == v2_application_name("6.17.1")


@pytest.mark.parametrize(
    ("named", "code", "detail"),
    [
        (
            RequestedVersions(
                policyengine_version="6.16.0", country_package_version="2.2.1"
            ),
            "unknown_policyengine_version",
            "No v2 worker is deployed for .py 6.16.0.",
        ),
        (
            RequestedVersions(
                policyengine_version="6.17.1", country_package_version="2.1.0"
            ),
            "country_package_version_mismatch",
            ".py 6.17.1 installs us package version 2.2.1, not 2.1.0.",
        ),
    ],
    ids=["no worker", "another country package"],
)
def test_versions_no_worker_has_are_refused(named, code, detail) -> None:
    workers = ManifestHouseholdWorkers(manifest_store(household_worker_version()))

    with pytest.raises(RequestedVersionsRefusedError) as raised:
        workers.worker("us", named)

    assert (raised.value.code, str(raised.value)) == (code, detail)


def test_a_worker_without_the_countrys_household_function_says_so() -> None:
    workers = ManifestHouseholdWorkers(
        manifest_store(household_worker_version(household_countries=("uk",)))
    )

    with pytest.raises(HouseholdFunctionUnavailableError) as raised:
        workers.worker("us", NO_VERSIONS)

    assert str(raised.value) == (
        f"the v2 worker for .py {POLICYENGINE_VERSION} has no household function for us"
    )


def test_an_empty_manifest_store_is_unavailable() -> None:
    with pytest.raises(VersionManifestUnavailableError):
        ManifestHouseholdWorkers({}).worker("us", NO_VERSIONS)


class UnreachableStore:
    """A manifest store whose every read fails, as an unreachable Modal Dict does."""

    def get(self, key: str, default: object = None) -> object:
        """Fail the read."""
        msg = f"Modal is unreachable for {key}"
        raise ConnectionError(msg)

    def __setitem__(self, key: str, value: object) -> None:
        """Fail the write."""
        raise ConnectionError(key)


def test_an_unreachable_manifest_store_is_unavailable() -> None:
    with pytest.raises(VersionManifestUnavailableError):
        ManifestHouseholdWorkers(UnreachableStore()).worker("us", NO_VERSIONS)


class FlakyStore:
    """A manifest store that answers once, then fails every read."""

    def __init__(self, stored: dict[str, object]) -> None:
        self.stored = stored
        self.reads_allowed = True

    def get(self, key: str, default: object = None) -> object:
        """Answer while reads are allowed."""
        if not self.reads_allowed:
            msg = "Modal is unreachable"
            raise ConnectionError(msg)
        return self.stored.get(key, default)

    def __setitem__(self, key: str, value: object) -> None:
        """Never written."""
        raise ConnectionError(key)


def test_a_store_that_stops_answering_is_unavailable_even_after_a_read() -> None:
    """Only an invalid stored manifest falls back to the last valid one."""
    store = FlakyStore(manifest_store(household_worker_version()))
    workers = ManifestHouseholdWorkers(store)
    workers.worker("us", NO_VERSIONS)
    store.reads_allowed = False

    with pytest.raises(VersionManifestUnavailableError):
        workers.worker("us", NO_VERSIONS)


class FakeModalFunction:
    """A deployed Modal function or class method, recording each spawn."""

    def __init__(self, call_id: str | None) -> None:
        self.call_id = call_id
        self.spawned: list[tuple[tuple, dict]] = []
        self.spawn = SimpleNamespace(aio=self._spawn)

    async def _spawn(self, *arguments, **keywords):
        self.spawned.append((arguments, keywords))
        return SimpleNamespace(object_id=self.call_id)


# Each household class defines only its own country's method.
HOUSEHOLD_METHOD_BY_CLASS = {
    "HouseholdWorkerUS": "calculate_household_us",
    "HouseholdWorkerUK": "calculate_household_uk",
}


CLASS_NOT_FOUND = "the app defines no such class"


class MissingClassMethod:
    """A method of a class the app doesn't define, looked up by name.

    Modal resolves the class when the method is first spawned, so the spawn
    raises Modal's not-found error.
    """

    def __init__(self) -> None:
        self.spawn = SimpleNamespace(aio=self._spawn)

    async def _spawn(self, *_arguments, **_keywords):
        raise modal.exception.NotFoundError(CLASS_NOT_FOUND)


class FakeHouseholdClass:
    """A Modal class looked up by name, whose household method spawns ``method``.

    The instance has only the looked-up class's method, under its name. With
    ``deployed`` False the app has no such class, as an app deployed before
    the household calculations were classes has none: hydrating the class and
    spawning its method both raise Modal's not-found error. ``hydrations``
    counts the caller's own ``hydrate`` calls.
    """

    def __init__(self, method: FakeModalFunction) -> None:
        self.method = method
        self.method_name: str | None = None
        self.deployed = True
        self.hydrations = 0
        self.hydrate = SimpleNamespace(aio=self._hydrate)

    async def _hydrate(self) -> FakeHouseholdClass:
        self.hydrations += 1
        if not self.deployed:
            raise modal.exception.NotFoundError(CLASS_NOT_FOUND)
        return self

    def __call__(self) -> SimpleNamespace:
        assert self.method_name is not None
        method = self.method if self.deployed else MissingClassMethod()
        return SimpleNamespace(**{self.method_name: method})


@pytest.fixture(autouse=True)
def no_modal_lookup(monkeypatch):
    """Refuse every Modal lookup a test hasn't replaced.

    These tests run where Modal credentials may be configured, so a lookup
    left to Modal would start real calls in the environment it names.
    """

    def refuse(*arguments, **keywords):
        msg = f"a test reached Modal: from_name{arguments!r} {keywords!r}"
        raise AssertionError(msg)

    monkeypatch.setattr(household_workers.modal.Function, "from_name", refuse)
    monkeypatch.setattr(household_workers.modal.Cls, "from_name", refuse)


@pytest.fixture
def modal_functions(monkeypatch):
    """Replace Modal's function lookup by name; return the lookups and the function."""
    looked_up: list[tuple[str, str, str]] = []
    function = FakeModalFunction("fc-household-function")

    def from_name(application_name, function_name, *, environment_name):
        looked_up.append((application_name, function_name, environment_name))
        return function

    monkeypatch.setattr(household_workers.modal.Function, "from_name", from_name)
    return looked_up, function


@pytest.fixture
def modal_household_classes(monkeypatch):
    """Replace Modal's class lookup by name; return the lookups and the class."""
    looked_up: list[tuple[str, str, str]] = []
    household_class = FakeHouseholdClass(FakeModalFunction("fc-household-1"))

    def from_name(application_name, class_name, *, environment_name):
        looked_up.append((application_name, class_name, environment_name))
        household_class.method_name = HOUSEHOLD_METHOD_BY_CLASS[class_name]
        return household_class

    monkeypatch.setattr(household_workers.modal.Cls, "from_name", from_name)
    return looked_up, household_class


JOB_ID = UUID("00000000-0000-4000-8000-0000000000aa")


@pytest.mark.asyncio
async def test_a_household_calculation_starts_on_its_countrys_class_with_its_job(
    modal_functions, modal_household_classes
):
    looked_up_classes, household_class = modal_household_classes
    looked_up_functions, _function = modal_functions
    worker = ManifestHouseholdWorkers(
        manifest_store(household_worker_version())
    ).worker("us", NO_VERSIONS)

    call_id = await ModalHouseholdFunctionCaller("staging").spawn(
        worker,
        {"calculation_id": str(JOB_ID)},
        household_job_id=JOB_ID,
        observability_context={"observability_id": "o-1"},
    )

    assert call_id == "fc-household-1"
    # The class restores from a memory snapshot with the model loaded; its
    # method keeps the name the manifest stores.
    assert looked_up_classes == [
        (v2_application_name(POLICYENGINE_VERSION), "HouseholdWorkerUS", "staging")
    ]
    assert looked_up_functions == []
    assert household_class.method.spawned == [
        (
            ({"calculation_id": str(JOB_ID)},),
            {
                "household_job_id": str(JOB_ID),
                "observability_context": {"observability_id": "o-1"},
            },
        )
    ]


@pytest.mark.asyncio
async def test_a_call_modal_gives_no_id_is_refused(modal_household_classes):
    _looked_up, household_class = modal_household_classes
    household_class.method.call_id = None
    worker = ManifestHouseholdWorkers(
        manifest_store(household_worker_version())
    ).worker("uk", NO_VERSIONS)

    with pytest.raises(RuntimeError, match="no call ID"):
        await ModalHouseholdFunctionCaller("staging").spawn(
            worker, {}, household_job_id=JOB_ID, observability_context=None
        )


@pytest.mark.asyncio
async def test_a_household_call_is_started_without_resolving_the_class_first(
    modal_functions, modal_household_classes
):
    # Modal resolves the class when its method is spawned. The caller resolved
    # it itself only to fall back to a plain function, which it no longer does.
    looked_up_functions, _function = modal_functions
    _looked_up_classes, household_class = modal_household_classes
    worker = ManifestHouseholdWorkers(
        manifest_store(household_worker_version())
    ).worker("uk", NO_VERSIONS)

    call_id = await ModalHouseholdFunctionCaller("staging").spawn(
        worker, {}, household_job_id=JOB_ID, observability_context=None
    )

    assert call_id == "fc-household-1"
    assert household_class.hydrations == 0
    assert looked_up_functions == []


@pytest.mark.asyncio
async def test_an_app_without_the_household_class_fails_the_call_and_starts_no_function(
    modal_functions, modal_household_classes
):
    # An app deployed before the household calculations were classes defines
    # them only as plain functions; the default names one after a move back
    # by hand, or after a deploy from a commit before the classes. Callers
    # start household calculations only through the classes.
    looked_up_functions, function = modal_functions
    _looked_up_classes, household_class = modal_household_classes
    household_class.deployed = False
    worker = ManifestHouseholdWorkers(
        manifest_store(household_worker_version())
    ).worker("uk", NO_VERSIONS)

    with pytest.raises(modal.exception.NotFoundError, match=CLASS_NOT_FOUND):
        await ModalHouseholdFunctionCaller("staging").spawn(
            worker,
            {"calculation_id": str(JOB_ID)},
            household_job_id=JOB_ID,
            observability_context=None,
        )

    assert looked_up_functions == []
    assert function.spawned == []


@pytest.mark.asyncio
async def test_a_household_callable_without_a_class_starts_as_a_function(
    modal_functions, modal_household_classes
):
    # Only the household calculations the contract maps to a class are class
    # methods; a callable it maps to no class is started as a plain function
    # of the app.
    looked_up_functions, function = modal_functions
    looked_up_classes, _household_class = modal_household_classes
    worker = dataclasses.replace(
        ManifestHouseholdWorkers(manifest_store(household_worker_version())).worker(
            "us", NO_VERSIONS
        ),
        function_name="a_function_of_another_kind",
    )

    call_id = await ModalHouseholdFunctionCaller("staging").spawn(
        worker, {}, household_job_id=JOB_ID, observability_context=None
    )

    assert call_id == "fc-household-function"
    assert looked_up_classes == []
    assert looked_up_functions == [
        (
            v2_application_name(POLICYENGINE_VERSION),
            "a_function_of_another_kind",
            "staging",
        )
    ]
    assert function.spawned == [
        (({},), {"household_job_id": str(JOB_ID), "observability_context": None})
    ]


@pytest.mark.asyncio
async def test_a_failed_spawn_on_the_class_is_not_retried_on_a_function(
    modal_functions, modal_household_classes
):
    # A call runs on the class's method or fails, and is never started twice.
    looked_up_functions, _function = modal_functions
    _looked_up_classes, household_class = modal_household_classes

    async def refuse(*_arguments, **_keywords):
        msg = "Modal refused the call"
        raise ConnectionError(msg)

    household_class.method.spawn = SimpleNamespace(aio=refuse)
    worker = ManifestHouseholdWorkers(
        manifest_store(household_worker_version())
    ).worker("us", NO_VERSIONS)

    with pytest.raises(ConnectionError, match="refused"):
        await ModalHouseholdFunctionCaller("staging").spawn(
            worker, {}, household_job_id=JOB_ID, observability_context=None
        )
    assert looked_up_functions == []


REPORT_RUN_ID = UUID("00000000-0000-4000-8000-0000000000ab")


@pytest.mark.asyncio
async def test_a_household_report_run_is_started_on_its_countrys_class_with_its_run(
    modal_household_classes,
):
    looked_up, household_class = modal_household_classes
    household_class.method.call_id = "fc-household-report-1"
    worker = ManifestHouseholdWorkers(
        manifest_store(household_worker_version())
    ).worker("uk", NO_VERSIONS)
    payload = {"baseline": {"calculation_id": str(JOB_ID)}, "reform": None}

    call_id = await ModalHouseholdFunctionCaller("staging").start_report_run(
        worker,
        payload,
        report_run_id=REPORT_RUN_ID,
        observability_context={"observability_id": "o-1"},
    )

    assert call_id == "fc-household-report-1"
    assert looked_up == [
        (v2_application_name(POLICYENGINE_VERSION), "HouseholdWorkerUK", "staging")
    ]
    assert household_class.method.spawned == [
        (
            (payload,),
            {
                "household_report_run_id": str(REPORT_RUN_ID),
                "observability_context": {"observability_id": "o-1"},
            },
        )
    ]


@pytest.mark.asyncio
async def test_a_report_run_call_modal_gives_no_id_is_refused(modal_household_classes):
    _looked_up, household_class = modal_household_classes
    household_class.method.call_id = None
    worker = ManifestHouseholdWorkers(
        manifest_store(household_worker_version())
    ).worker("us", NO_VERSIONS)

    with pytest.raises(RuntimeError, match="no call ID"):
        await ModalHouseholdFunctionCaller("staging").start_report_run(
            worker, {}, report_run_id=REPORT_RUN_ID, observability_context=None
        )


CALCULATION_ID = UUID("00000000-0000-4000-8000-0000000000ac")


@pytest.mark.asyncio
async def test_an_extra_calculation_is_started_on_its_countrys_class_with_its_row(
    modal_household_classes,
):
    """The household method is given the extra calculation's row to record."""
    looked_up, household_class = modal_household_classes
    household_class.method.call_id = "fc-extra-calculation-1"
    worker = ManifestHouseholdWorkers(
        manifest_store(household_worker_version())
    ).worker("us", NO_VERSIONS)
    payload = {"calculation_id": str(CALCULATION_ID)}

    call_id = await ModalHouseholdFunctionCaller(
        "staging"
    ).start_household_run_calculation(
        worker,
        payload,
        household_run_calculation_id=CALCULATION_ID,
        observability_context={"observability_id": "o-1"},
    )

    assert call_id == "fc-extra-calculation-1"
    assert looked_up == [
        (v2_application_name(POLICYENGINE_VERSION), "HouseholdWorkerUS", "staging")
    ]
    assert household_class.method.spawned == [
        (
            (payload,),
            {
                "household_run_calculation_id": str(CALCULATION_ID),
                "observability_context": {"observability_id": "o-1"},
            },
        )
    ]
