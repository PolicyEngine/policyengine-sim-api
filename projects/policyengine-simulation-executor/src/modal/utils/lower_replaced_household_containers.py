"""Keep household containers running only in two versions' v2 apps.

The simulation service sends a household calculation to the v2 worker of the
.py version the request names, the one API v1 is deployed with. After a newer
version deploys, that is normally the version before the v2 version manifest's
default until API v1 is upgraded, and then the default. It calls only the household
classes' methods (``HouseholdWorkerUS``, ``HouseholdWorkerUK``). A deploy of
``src/modal/v2_app.py`` gives each household class its environment's minimum
container count (``src/modal/v2_household_scaling.py``; one in production).
Apps deployed before the classes have only plain household functions of the
methods' names, and gave them that minimum. Every .py version's v2 app stays
deployed, those apps included. This script only changes minimums and never
runs a calculation, so it still reaches those apps' functions by name.
So once a deploy has moved the default, the deploy workflow runs this, which,
through Modal's ``Obj.update_autoscaler`` for a class and
``Function.autoscaler.update`` for a function:

1. sets the default's household classes to the environment's minimum
   (``--default-min-containers``), since an earlier run may have set them to
   0 while the app wasn't the default, and a rerun of a deployment's failed
   jobs can make it the default without deploying it again. For a class the
   default doesn't define, it sets the household function of the method's
   name instead; the default's functions are otherwise left as deployed;
2. leaves the app of the version before the default as it is, so a deploy
   changes nothing for API v1 when it is on that version;
3. sets the minimum to 0 on the household classes and functions of every
   other deployed v2 app in the environment.

A later ``modal deploy`` of an app gives its classes and functions the
deploy's minimums again.

- **The default** is the default worker's app, read from the manifest as
  stored. ``modal app list`` must list it as deployed, or the list can't be
  trusted (another format, or another environment's), and nothing changes.
  No other app whose name matches it, ignoring letter case, is lowered.
- **The version before the default** is the newest one in the manifest that is
  older than the default (``version_before_default``), matched by its app's
  name in the same way. One the list doesn't show changes nothing.
- **The apps it lowers** are those ``modal app list --json`` lists as
  deployed under a v2 worker app's name (``policyengine-simulation-v2-py``
  and a version), including any whose deploy failed before the manifest
  named it. The v1 apps and every other app are left alone.
- **Only the minimum changes**: an app's idle window and container limit
  stay as deployed. An update counts only when the settings Modal returns
  hold the minimum requested.

Exit status 0 when every change was made, a replaced app without household
classes or functions (an app from before them) included; 1 when any update
failed, the default had neither a household class nor its function, or Modal
reported another minimum, after every other class and function was tried.
When the manifest or the app list can't be read, it raises before changing
anything.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, Protocol

import modal
from policyengine_simulation_contract.household_execution import (
    household_callable_name,
    household_worker_class_name,
)
from policyengine_simulation_contract.installed_bundle import SUPPORTED_COUNTRIES
from policyengine_simulation_contract.worker_manifest import (
    V1_ROUTING_STATE_NAME,
    V2_APPLICATION_PREFIX,
    V2ManifestStore,
    assert_separate_manifest_names,
    read_v2_manifest,
    version_before_default,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Sequence

HOUSEHOLD_FUNCTION_NAMES: tuple[str, ...] = tuple(
    household_callable_name(country) for country in SUPPORTED_COUNTRIES
)
# Each household function's name, and the class whose method has that name. A
# function without a class (none today) gets the default's minimum itself.
HOUSEHOLD_CLASS_BY_FUNCTION: dict[str, str] = {
    function_name: class_name
    for function_name in HOUSEHOLD_FUNCTION_NAMES
    if (class_name := household_worker_class_name(function_name)) is not None
}
# The minimum a replaced app's household classes and functions keep.
REPLACED_MIN_CONTAINERS = 0
_WHOLE_NUMBER = re.compile(r"[0-9]+")
# The state ``modal app list --json`` gives an app that is deployed.
DEPLOYED_STATE = "deployed"
# A v2 worker app's name: the prefix and a version with its dots and plus
# signs turned into hyphens, as v2_application_name makes it.
_V2_WORKER_APPLICATION = re.compile(
    re.escape(V2_APPLICATION_PREFIX) + r"[A-Za-z0-9][A-Za-z0-9_-]*"
)
# Settings that would make the Modal client print colour codes into the JSON.
_COLOUR_VARIABLES = ("FORCE_COLOR", "TTY_COMPATIBLE")


class HouseholdContainerLoweringError(RuntimeError):
    """The manifest or the app list could not be opened or read; nothing changed."""


class AutoscalerSettings(Protocol):
    """A function's autoscaler settings, as Modal returns them after an update."""

    @property
    def min_containers(self) -> int | None:
        """The minimum container count; None when Modal holds none, which is 0."""
        ...


class FunctionAutoscaler(Protocol):
    """A deployed function's autoscaler, ``Function.autoscaler`` in Modal."""

    def update(self, *, min_containers: int) -> AutoscalerSettings:
        """Change the minimum container count until the app's next deploy."""
        ...


class AutoscaledFunction(Protocol):
    """A deployed Modal function whose autoscaler settings can be changed."""

    @property
    def autoscaler(self) -> FunctionAutoscaler:
        """The function's autoscaler."""
        ...


class FunctionLookup(Protocol):
    """Find a deployed function by app, function and Modal environment."""

    def __call__(
        self, application_name: str, function_name: str, environment: str
    ) -> AutoscaledFunction:
        """Return the function; Modal raises NotFoundError when it is used."""
        ...


class AutoscaledClassInstance(Protocol):
    """An instance of a deployed Modal class, whose autoscaler can be changed."""

    def update_autoscaler(self, *, min_containers: int) -> AutoscalerSettings:
        """Change the class's minimum container count until the app's next deploy."""
        ...


class ClassLookup(Protocol):
    """Find an instance of a deployed class by app, class and Modal environment."""

    def __call__(
        self, application_name: str, class_name: str, environment: str
    ) -> AutoscaledClassInstance:
        """Return the instance; Modal raises NotFoundError when it is used."""
        ...


@dataclass(frozen=True)
class MinimumChange:
    """A minimum container count to give one household class or function."""

    application_name: str
    # The class's or function's name.
    name: str
    kind: Literal["class", "function"]
    min_containers: int
    # The default's classes are the ones the simulation service calls; an app
    # deployed before the classes has only functions, which it can't call.
    of_default: bool


@dataclass(frozen=True)
class MinimumOutcome:
    """What happened to one household class's or function's minimum."""

    application_name: str
    name: str
    result: Literal["set", "lowered", "no such class", "no such function", "failed"]
    detail: str = ""

    def line(self) -> str:
        """Return the outcome as one line of the run's output."""
        line = f"{self.result}: {self.application_name}.{self.name}"
        return f"{line}: {self.detail}" if self.detail else line


@dataclass(frozen=True)
class CalledApplications:
    """The apps whose household containers stay running."""

    # The default worker's app.
    default: str
    # The app of the version before the default; None when there is none.
    before_default: str | None


def called_applications(store: V2ManifestStore) -> CalledApplications:
    """Return the apps of the manifest's default worker and of the version before it.

    Raises HouseholdContainerLoweringError when the manifest can't be read,
    isn't valid, or hasn't been published.
    """
    try:
        manifest = read_v2_manifest(store)
    except Exception as error:
        msg = f"the v2 version manifest could not be read: {error}"
        raise HouseholdContainerLoweringError(msg) from error
    if manifest is None:
        msg = "the v2 version manifest has not been published"
        raise HouseholdContainerLoweringError(msg)
    version_before = version_before_default(manifest)
    return CalledApplications(
        default=manifest.versions[manifest.default_version].application_name,
        before_default=(
            None
            if version_before is None
            else manifest.versions[version_before].application_name
        ),
    )


def deployed_v2_applications(app_list: str, *, default_application: str) -> list[str]:
    """Return each deployed v2 worker app in ``app_list`` but the default's.

    ``app_list`` is what ``modal app list --json`` prints. The names come
    sorted, each once. Raises HouseholdContainerLoweringError when it isn't a
    JSON list of objects that each have a text name and state, or doesn't
    list the default's app as deployed.
    """
    try:
        entries = json.loads(app_list)
    except json.JSONDecodeError as error:
        msg = "modal app list did not print JSON"
        raise HouseholdContainerLoweringError(msg) from error
    if not isinstance(entries, list):
        msg = "modal app list did not print a JSON list"
        raise HouseholdContainerLoweringError(msg)
    others: set[str] = set()
    default_listed = False
    for entry in entries:
        if not (
            isinstance(entry, dict)
            and isinstance(entry.get("description"), str)
            and isinstance(entry.get("state"), str)
        ):
            msg = f"modal app list printed an entry without a name and state: {entry!r}"
            raise HouseholdContainerLoweringError(msg)
        name = entry["description"]
        if entry["state"] != DEPLOYED_STATE:
            continue
        if name.casefold() == default_application.casefold():
            default_listed = True
        elif _V2_WORKER_APPLICATION.fullmatch(name):
            others.add(name)
    if not default_listed:
        msg = (
            f"modal app list does not list the v2 default's app "
            f"{default_application} as deployed, so the list can't be trusted"
        )
        raise HouseholdContainerLoweringError(msg)
    return sorted(others)


def planned_changes(
    default_application: str,
    replaced_applications: Iterable[str],
    *,
    default_min_containers: int,
) -> list[MinimumChange]:
    """Return the default's classes at ``default_min_containers``, then the rest at 0.

    The default comes first, so its containers start before any other app's
    stop. Each replaced app's classes come before its functions.
    """
    return [
        _default_change(default_application, function_name, default_min_containers)
        for function_name in HOUSEHOLD_FUNCTION_NAMES
    ] + [
        change
        for application_name in replaced_applications
        for change in (
            *(
                MinimumChange(
                    application_name,
                    class_name,
                    "class",
                    REPLACED_MIN_CONTAINERS,
                    of_default=False,
                )
                for class_name in HOUSEHOLD_CLASS_BY_FUNCTION.values()
            ),
            *(
                MinimumChange(
                    application_name,
                    function_name,
                    "function",
                    REPLACED_MIN_CONTAINERS,
                    of_default=False,
                )
                for function_name in HOUSEHOLD_FUNCTION_NAMES
            ),
        )
    ]


def _default_change(
    default_application: str, function_name: str, min_containers: int
) -> MinimumChange:
    """Return the change to the default's class for ``function_name``.

    For a function without a class, the change is to the function itself.
    """
    class_name = HOUSEHOLD_CLASS_BY_FUNCTION.get(function_name)
    if class_name is None:
        return MinimumChange(
            default_application,
            function_name,
            "function",
            min_containers,
            of_default=True,
        )
    return MinimumChange(
        default_application, class_name, "class", min_containers, of_default=True
    )


def apply_changes(
    changes: Iterable[MinimumChange],
    *,
    environment: str,
    lookup: FunctionLookup,
    class_lookup: ClassLookup,
) -> list[MinimumOutcome]:
    """Make each change; every one is tried, whatever happened to those before it.

    A default's class the app doesn't define is followed by its function's
    change, at the same minimum.
    """
    outcomes: list[MinimumOutcome] = []
    for change in changes:
        outcome = _apply(
            change, environment=environment, lookup=lookup, class_lookup=class_lookup
        )
        outcomes.append(outcome)
        if change.of_default and outcome.result == "no such class":
            outcomes.append(
                _apply(
                    MinimumChange(
                        change.application_name,
                        _function_of_class(change.name),
                        "function",
                        change.min_containers,
                        of_default=True,
                    ),
                    environment=environment,
                    lookup=lookup,
                    class_lookup=class_lookup,
                )
            )
    return outcomes


def _function_of_class(class_name: str) -> str:
    return next(
        function_name
        for function_name, name in HOUSEHOLD_CLASS_BY_FUNCTION.items()
        if name == class_name
    )


def _update(
    change: MinimumChange,
    *,
    environment: str,
    lookup: FunctionLookup,
    class_lookup: ClassLookup,
) -> AutoscalerSettings:
    if change.kind == "class":
        return class_lookup(
            change.application_name, change.name, environment
        ).update_autoscaler(min_containers=change.min_containers)
    return lookup(change.application_name, change.name, environment).autoscaler.update(
        min_containers=change.min_containers
    )


def _not_found_outcome(
    change: MinimumChange, error: modal.exception.NotFoundError
) -> MinimumOutcome:
    """Return the outcome of a change whose class or function Modal can't find.

    A default's missing class falls back to its function (``apply_changes``),
    so only a default's missing function fails the run.
    """
    if change.of_default and change.kind == "function":
        return MinimumOutcome(
            change.application_name,
            change.name,
            "failed",
            f"{type(error).__name__}: {error}",
        )
    if change.kind == "class":
        return MinimumOutcome(change.application_name, change.name, "no such class")
    return MinimumOutcome(change.application_name, change.name, "no such function")


def _apply(
    change: MinimumChange,
    *,
    environment: str,
    lookup: FunctionLookup,
    class_lookup: ClassLookup,
) -> MinimumOutcome:
    application_name, name = change.application_name, change.name
    try:
        settings = _update(
            change, environment=environment, lookup=lookup, class_lookup=class_lookup
        )
    except modal.exception.NotFoundError as error:
        return _not_found_outcome(change, error)
    # Each failure is reported, and the other classes and functions are still
    # changed.
    except Exception as error:  # noqa: BLE001
        return MinimumOutcome(
            application_name, name, "failed", f"{type(error).__name__}: {error}"
        )
    reported = settings.min_containers or 0
    if reported != change.min_containers:
        return MinimumOutcome(
            application_name,
            name,
            "failed",
            f"Modal reports a minimum of {reported}, not {change.min_containers}",
        )
    if change.of_default:
        return MinimumOutcome(
            application_name, name, "set", f"minimum {change.min_containers}"
        )
    return MinimumOutcome(application_name, name, "lowered")


def list_applications(
    environment: str,
    *,
    run: Callable[..., subprocess.CompletedProcess[str]] = (subprocess.run),
) -> str:
    """Return what ``modal app list --json`` prints for ``environment``.

    It runs the Modal client of this interpreter, isolated (``-I``), so
    neither the working directory nor PYTHONPATH can put this project's
    ``src/modal`` in its place, and without colour codes. Raises
    HouseholdContainerLoweringError when the command fails.
    """
    command_environment = {
        name: value
        for name, value in os.environ.items()
        if name not in _COLOUR_VARIABLES
    }
    command_environment["NO_COLOR"] = "1"
    completed = run(
        [
            sys.executable,
            "-I",
            "-m",
            "modal",
            "app",
            "list",
            "--env",
            environment,
            "--json",
        ],
        capture_output=True,
        text=True,
        check=False,
        env=command_environment,
    )
    if completed.returncode != 0:
        msg = (
            f"modal app list exited with status {completed.returncode}: "
            f"{completed.stderr.strip()}"
        )
        raise HouseholdContainerLoweringError(msg)
    return completed.stdout


def modal_function(
    application_name: str, function_name: str, environment: str
) -> AutoscaledFunction:
    """Return the deployed Modal function, found when it is first used.

    Its ``autoscaler.update`` raises NotFoundError for a missing app or
    function.
    """
    return modal.Function.from_name(
        application_name, function_name, environment_name=environment
    )


def modal_class(
    application_name: str, class_name: str, environment: str
) -> AutoscaledClassInstance:
    """Return an instance of the deployed Modal class, found when it is first used.

    Its ``update_autoscaler`` raises NotFoundError for a missing app or class.
    Modal 1.6.4 implements it with the deprecated
    ``Function.update_autoscaler``, so each class update prints Modal's
    deprecation warning; an ``Obj`` has no ``autoscaler`` to use instead.
    """
    return modal.Cls.from_name(
        application_name, class_name, environment_name=environment
    )()


def open_manifest(manifest_name: str, environment: str) -> V2ManifestStore:
    """Return the manifest's Modal Dict, which must already exist."""
    return modal.Dict.from_name(
        manifest_name, environment_name=environment, create_if_missing=False
    )


def lower_replaced_household_containers(  # noqa: PLR0913  # each Modal access is passed in for the tests
    *,
    environment: str,
    manifest_name: str,
    default_min_containers: int,
    open_manifest: Callable[[str, str], V2ManifestStore],
    list_apps: Callable[[str], str],
    lookup: FunctionLookup,
    class_lookup: ClassLookup,
    report: Callable[[str], object] = print,
) -> int:
    """Set the default's household classes, lower the replaced; return the exit status.

    The app of the version before the default is left as it is. Reads the
    manifest before listing the apps, and changes nothing unless both could be
    read. Raises ValueError for a manifest name that is empty
    or names the v1 routing state, or a negative ``default_min_containers``.
    """
    if default_min_containers < 0:
        msg = f"the default's minimum must be 0 or more, not {default_min_containers}"
        raise ValueError(msg)
    assert_separate_manifest_names(v1_name=V1_ROUTING_STATE_NAME, v2_name=manifest_name)
    try:
        store = open_manifest(manifest_name, environment)
    except Exception as error:
        msg = f"the v2 version manifest could not be opened: {error}"
        raise HouseholdContainerLoweringError(msg) from error
    called = called_applications(store)
    others = deployed_v2_applications(
        list_apps(environment), default_application=called.default
    )
    before_default = (called.before_default or "").casefold()
    replaced = [name for name in others if name.casefold() != before_default]
    report(f"the v2 default: {called.default}")
    if len(replaced) < len(others):
        report(
            f"the version before the default, left as it is: {called.before_default}"
        )
    if not replaced:
        report("no replaced v2 app is deployed")
    outcomes = apply_changes(
        planned_changes(
            called.default,
            replaced,
            default_min_containers=default_min_containers,
        ),
        environment=environment,
        lookup=lookup,
        class_lookup=class_lookup,
    )
    for outcome in outcomes:
        report(outcome.line())
    failed = [outcome for outcome in outcomes if outcome.result == "failed"]
    if not failed:
        return 0
    names = ", ".join(
        f"{outcome.application_name}.{outcome.name}" for outcome in failed
    )
    if len(failed) == 1:
        report(f"1 household class or function was not changed: {names}")
    else:
        report(
            f"{len(failed)} household classes or functions were not changed: {names}"
        )
    return 1


def _argument_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Set the v2 default's household classes to the environment's "
            "minimum container count, leave the app of the version before the "
            "default as it is, and set every other deployed v2 app's household "
            "classes and functions to 0."
        )
    )
    parser.add_argument(
        "--environment", required=True, help="The Modal environment, such as main."
    )
    parser.add_argument(
        "--manifest-name",
        required=True,
        help="The v2 version manifest's Modal Dict.",
    )
    parser.add_argument(
        "--default-min-containers",
        required=True,
        type=_container_count,
        help="The minimum the deploy gave the v2 app's household classes.",
    )
    return parser


def _container_count(value: str) -> int:
    """Return ``value`` as a whole number of containers, in ASCII digits only."""
    if not _WHOLE_NUMBER.fullmatch(value):
        msg = f"must be a whole number of 0 or more, not {value!r}"
        raise argparse.ArgumentTypeError(msg)
    return int(value)


def main(
    argv: Sequence[str] | None = None,
    *,
    open_manifest: Callable[[str, str], V2ManifestStore] = open_manifest,
    list_apps: Callable[[str], str] = list_applications,
    lookup: FunctionLookup = modal_function,
    class_lookup: ClassLookup = modal_class,
) -> int:
    """Run with the command line's environment and manifest; return the exit status."""
    parser = _argument_parser()
    args = parser.parse_args(argv)
    if not args.environment.strip():
        parser.error("--environment must name a Modal environment")
    return lower_replaced_household_containers(
        environment=args.environment,
        manifest_name=args.manifest_name,
        default_min_containers=args.default_min_containers,
        open_manifest=open_manifest,
        list_apps=list_apps,
        lookup=lookup,
        class_lookup=class_lookup,
    )


if __name__ == "__main__":
    sys.exit(main())
