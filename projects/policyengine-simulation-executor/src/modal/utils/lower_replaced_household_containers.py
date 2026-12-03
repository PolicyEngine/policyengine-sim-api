"""Keep household containers running only in the v2 default's app.

The simulation service sends household calculations only to the household
functions of the v2 version manifest's default worker. A deploy of
``src/modal/v2_app.py`` gives each household function its environment's
minimum container count (``src/modal/v2_household_scaling.py``; one in
production), and every .py version's v2 app stays deployed. So once a deploy
has moved the default, the deploy workflow runs this, which, through Modal's
``Function.autoscaler.update``:

1. sets the default's household functions to the environment's minimum
   (``--default-min-containers``), since an earlier run may have set them to
   0 while the app wasn't the default, and a rerun of a deployment's failed
   jobs can make it the default without deploying it again;
2. sets the minimum to 0 on the household functions of every other deployed
   v2 app in the environment.

A later ``modal deploy`` of an app gives its functions the deploy's minimum
again.

- **The default** is the default worker's app, read from the manifest as
  stored. ``modal app list`` must list it as deployed, or the list can't be
  trusted (another format, or another environment's), and nothing changes.
  No other app whose name matches it, ignoring letter case, is lowered.
- **The apps it lowers** are those ``modal app list --json`` lists as
  deployed under a v2 worker app's name (``policyengine-simulation-v2-py``
  and a version), including any whose deploy failed before the manifest
  named it. The v1 apps and every other app are left alone.
- **Only the minimum changes**: an app's idle window and container limit
  stay as deployed. An update counts only when the settings Modal returns
  hold the minimum requested.

Exit status 0 when every change was made, a replaced app without household
functions (an app from before them) included; 1 when any update failed, a
default's function was missing, or Modal reported another minimum, after
every other function was tried. When the manifest or the app list can't be
read, it raises before changing anything.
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
)
from policyengine_simulation_contract.stage12_bundle import SUPPORTED_COUNTRIES
from policyengine_simulation_contract.stage12_manifest import (
    V1_ROUTING_STATE_NAME,
    V2_APPLICATION_PREFIX,
    V2ManifestStore,
    assert_separate_manifest_names,
    read_v2_manifest,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Sequence

HOUSEHOLD_FUNCTION_NAMES: tuple[str, ...] = tuple(
    household_callable_name(country) for country in SUPPORTED_COUNTRIES
)
# The minimum a replaced app's household functions keep.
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


@dataclass(frozen=True)
class MinimumChange:
    """A minimum container count to give one household function."""

    application_name: str
    function_name: str
    min_containers: int
    # The default's functions must exist: the simulation service calls them.
    of_default: bool


@dataclass(frozen=True)
class MinimumOutcome:
    """What happened to one household function's minimum."""

    application_name: str
    function_name: str
    result: Literal["set", "lowered", "no such function", "failed"]
    detail: str = ""

    def line(self) -> str:
        """Return the outcome as one line of the run's output."""
        line = f"{self.result}: {self.application_name}.{self.function_name}"
        return f"{line}: {self.detail}" if self.detail else line


def default_application_name(store: V2ManifestStore) -> str:
    """Return the name of the app the manifest's default worker runs in.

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
    return manifest.versions[manifest.default_version].application_name


def replaced_v2_applications(app_list: str, *, default_application: str) -> list[str]:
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
    replaced: set[str] = set()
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
            replaced.add(name)
    if not default_listed:
        msg = (
            f"modal app list does not list the v2 default's app "
            f"{default_application} as deployed, so the list can't be trusted"
        )
        raise HouseholdContainerLoweringError(msg)
    return sorted(replaced)


def planned_changes(
    default_application: str,
    replaced_applications: Iterable[str],
    *,
    default_min_containers: int,
) -> list[MinimumChange]:
    """Return the default's functions at ``default_min_containers``, then the rest at 0.

    The default comes first, so its containers start before any other app's
    stop.
    """
    return [
        MinimumChange(
            default_application, function_name, default_min_containers, of_default=True
        )
        for function_name in HOUSEHOLD_FUNCTION_NAMES
    ] + [
        MinimumChange(
            application_name,
            function_name,
            REPLACED_MIN_CONTAINERS,
            of_default=False,
        )
        for application_name in replaced_applications
        for function_name in HOUSEHOLD_FUNCTION_NAMES
    ]


def apply_changes(
    changes: Iterable[MinimumChange], *, environment: str, lookup: FunctionLookup
) -> list[MinimumOutcome]:
    """Make each change; every one is tried, whatever happened to those before it."""
    return [
        _apply(change, environment=environment, lookup=lookup) for change in changes
    ]


def _apply(
    change: MinimumChange, *, environment: str, lookup: FunctionLookup
) -> MinimumOutcome:
    application_name, function_name = change.application_name, change.function_name
    try:
        settings = lookup(
            application_name, function_name, environment
        ).autoscaler.update(min_containers=change.min_containers)
    except modal.exception.NotFoundError as error:
        if change.of_default:
            return MinimumOutcome(
                application_name,
                function_name,
                "failed",
                f"{type(error).__name__}: {error}",
            )
        return MinimumOutcome(application_name, function_name, "no such function")
    # Each failure is reported, and the other functions are still changed.
    except Exception as error:  # noqa: BLE001
        return MinimumOutcome(
            application_name,
            function_name,
            "failed",
            f"{type(error).__name__}: {error}",
        )
    reported = settings.min_containers or 0
    if reported != change.min_containers:
        return MinimumOutcome(
            application_name,
            function_name,
            "failed",
            f"Modal reports a minimum of {reported}, not {change.min_containers}",
        )
    if change.of_default:
        return MinimumOutcome(
            application_name,
            function_name,
            "set",
            f"minimum {change.min_containers}",
        )
    return MinimumOutcome(application_name, function_name, "lowered")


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
    report: Callable[[str], object] = print,
) -> int:
    """Set the default's household functions, lower the rest; return the exit status.

    Reads the default before listing the apps, and changes nothing unless
    both could be read. Raises ValueError for a manifest name that is empty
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
    default_application = default_application_name(store)
    applications = replaced_v2_applications(
        list_apps(environment), default_application=default_application
    )
    report(f"the v2 default: {default_application}")
    if not applications:
        report("no replaced v2 app is deployed")
    outcomes = apply_changes(
        planned_changes(
            default_application,
            applications,
            default_min_containers=default_min_containers,
        ),
        environment=environment,
        lookup=lookup,
    )
    for outcome in outcomes:
        report(outcome.line())
    failed = [outcome for outcome in outcomes if outcome.result == "failed"]
    if not failed:
        return 0
    names = ", ".join(
        f"{outcome.application_name}.{outcome.function_name}" for outcome in failed
    )
    if len(failed) == 1:
        report(f"1 household function was not changed: {names}")
    else:
        report(f"{len(failed)} household functions were not changed: {names}")
    return 1


def _argument_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Set the v2 default's household functions to the environment's "
            "minimum container count, and every other deployed v2 app's to 0."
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
        help="The minimum the deploy gave the v2 app's household functions.",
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
    )


if __name__ == "__main__":
    sys.exit(main())
