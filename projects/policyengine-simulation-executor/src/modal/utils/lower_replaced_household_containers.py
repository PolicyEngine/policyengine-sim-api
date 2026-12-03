"""Stop keeping household containers running in replaced v2 apps.

The simulation service sends household calculations only to the household
functions of the v2 version manifest's default worker. A deploy of
``src/modal/v2_app.py`` gives each household function its environment's
minimum container count (``src/modal/v2_household_scaling.py``; one in
production), and every .py version's v2 app stays deployed. So once a deploy
has moved the default, the deploy workflow runs this, which sets the minimum
to 0 on the household functions of every other deployed v2 app in the
environment, through Modal's ``update_autoscaler``. A later ``modal deploy``
of such an app gives its functions the deploy's minimum again.

- **The app it keeps** is the default worker's, read from the manifest as
  stored. No app whose name matches it, ignoring letter case, is changed.
- **The apps it changes** are those ``modal app list --json`` lists as
  deployed under a v2 worker app's name (``policyengine-simulation-v2-py``
  and a version), including any whose deploy failed before the manifest
  named it. The v1 apps and every other app are left alone.
- **Only the minimum changes**: an app's idle window and container limit
  stay as deployed.

Exit status 0 when every household function of those apps was lowered, or
doesn't exist (an app from before the household functions); 1 when any
update failed, after every other function was tried. When the manifest or
the app list can't be read, it raises before changing anything.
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


class AutoscaledFunction(Protocol):
    """A deployed Modal function whose autoscaler settings can be changed."""

    def update_autoscaler(self, *, min_containers: int) -> object:
        """Change the function's minimum container count until its next deploy."""
        ...


class FunctionLookup(Protocol):
    """Find a deployed function by app, function and Modal environment."""

    def __call__(
        self, application_name: str, function_name: str, environment: str
    ) -> AutoscaledFunction:
        """Return the function; Modal raises NotFoundError when it is used."""
        ...


@dataclass(frozen=True)
class LoweringOutcome:
    """What happened to one household function of one replaced app."""

    application_name: str
    function_name: str
    result: Literal["lowered", "no such function", "failed"]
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
    JSON list of objects that each have a text name and state.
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
    for entry in entries:
        if not (
            isinstance(entry, dict)
            and isinstance(entry.get("description"), str)
            and isinstance(entry.get("state"), str)
        ):
            msg = f"modal app list printed an entry without a name and state: {entry!r}"
            raise HouseholdContainerLoweringError(msg)
        name = entry["description"]
        if (
            entry["state"] == DEPLOYED_STATE
            and _V2_WORKER_APPLICATION.fullmatch(name)
            and name.casefold() != default_application.casefold()
        ):
            replaced.add(name)
    return sorted(replaced)


def lower_household_functions(
    applications: Iterable[str], *, environment: str, lookup: FunctionLookup
) -> list[LoweringOutcome]:
    """Set the minimum to 0 on each household function of ``applications``.

    Every function is tried, whatever happened to the ones before it.
    """
    return [
        _lower(application_name, function_name, environment, lookup)
        for application_name in applications
        for function_name in HOUSEHOLD_FUNCTION_NAMES
    ]


def _lower(
    application_name: str, function_name: str, environment: str, lookup: FunctionLookup
) -> LoweringOutcome:
    try:
        lookup(application_name, function_name, environment).update_autoscaler(
            min_containers=REPLACED_MIN_CONTAINERS
        )
    except modal.exception.NotFoundError:
        return LoweringOutcome(application_name, function_name, "no such function")
    # Each failure is reported, and the other functions are still lowered.
    except Exception as error:  # noqa: BLE001
        return LoweringOutcome(
            application_name,
            function_name,
            "failed",
            f"{type(error).__name__}: {error}",
        )
    return LoweringOutcome(application_name, function_name, "lowered")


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
    """Return the deployed Modal function, found when it is first used."""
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
    default_min_containers: int,  # noqa: ARG001  # placeholder until the change
    open_manifest: Callable[[str, str], V2ManifestStore],
    list_apps: Callable[[str], str],
    lookup: FunctionLookup,
    report: Callable[[str], object] = print,
) -> int:
    """Lower every replaced v2 app's household functions; return the exit status.

    Reads the default before listing the apps, and changes nothing unless
    both could be read. Raises ValueError for a manifest name that is empty
    or names the v1 routing state.
    """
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
    report(f"kept: {default_application}, the v2 default")
    if not applications:
        report("no replaced v2 app is deployed")
        return 0
    outcomes = lower_household_functions(
        applications, environment=environment, lookup=lookup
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
        report(f"1 household function still keeps its containers: {names}")
    else:
        report(
            f"{len(failed)} household functions still keep their containers: {names}"
        )
    return 1


def _argument_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Set the minimum container count to 0 on the household functions "
            "of every deployed v2 app but the v2 default's."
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
    # Placeholder until the change.
    parser.add_argument("--default-min-containers", type=int, required=True)
    return parser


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
