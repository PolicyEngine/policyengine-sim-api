"""Load a household class's model, and calculate once, before Modal's snapshot.

``HouseholdWorkerUS`` and ``HouseholdWorkerUK`` in ``src/modal/v2_app.py``
call :func:`load_household_model_before_snapshot` from their
``@modal.enter(snap=True)`` hook. Every container restored from the snapshot
then starts with the country's household model in memory
(``household_calculation.load_country_household_model`` keeps it for the
process), so a call no longer waits for the package import and the
tax-benefit system build.

In a container Modal snapshots, the hook also calculates the release
validation's household (``household_validation.household_validation_request``:
one adult with employment income, under current law) for the current UTC
year, the year most requests name. A process's first calculation for a year
builds the parameter values at that year, which the model keeps for later
calculations, so each restored container's first call skips that work for
the year. The hook:

- **Calculates only where Modal takes the snapshot.** Modal runs the hook in
  every container that isn't restored, and takes a snapshot only where its
  worker set ``MODAL_ENABLE_SNAP_RESTORE`` to ``1``. Elsewhere the
  calculation would only delay the container's first call.
- **Needs no connection and no Secret.** A household calculation reads no
  dataset and no database, and the household image holds no Secret but the
  database one, which only a call's recording reads.
- **Writes no telemetry.** It configures no observability and calculates
  with no runtime, so it writes no operation record or span, and the
  container's first call is still number 1 (``ContainerCalls`` in
  ``src/modal/container_calls.py``). It doesn't calculate a reform: a
  request's reform builds its own parameter values.
- **Is never fatal.** A failure logs a warning, and the container starts as
  it would without the hook's work: its first call loads the model, or runs
  the model's first calculation, itself. After the calculation it collects
  garbage, also when the calculation failed.
- **Says the calculation ran.** It writes the calculation's duration to
  standard error, which Modal keeps in the container's log. Nothing has
  configured logging when the hook runs (the observability runtime is built
  at the first call), so Python's logging drops an INFO record and writes
  only warnings, through its last-resort handler.

The executor modules it uses are looked up when it runs, not when ``v2_app``
imports this module, as the household calls look them up.
"""

from __future__ import annotations

import gc
import logging
import os
import sys
import time
from datetime import UTC, datetime

logger = logging.getLogger(__name__)

# Modal's worker sets this to "1" in the containers it takes a snapshot from
# or restores (``run_function`` in modal/_container_entrypoint.py, Modal
# 1.6.4). Restored containers don't run the snapshot hook.
SNAPSHOT_FLAG_ENV_NAME = "MODAL_ENABLE_SNAP_RESTORE"


def load_household_model_before_snapshot(
    country: str, *, application_name: str
) -> None:
    """Load ``country``'s household model, and calculate once where Modal snapshots.

    ``application_name`` is the v2 app's name, which the calculation reports
    as its worker's, as a call's does. Raises nothing: an exception from a
    snapshot hook would fail the container's start.
    """
    try:
        from policyengine_simulation_executor import (  # noqa: PLC0415  # Modal class body: loaded in the worker container, not at deploy time
            household_calculation,
        )

        household_calculation.load_country_household_model(country)
    except Exception:  # noqa: BLE001  # the hook only makes first calls faster
        logger.warning(
            "%s household model not loaded before the snapshot; each "
            "container's first call loads it",
            country.upper(),
            exc_info=True,
        )
        return
    if os.environ.get(SNAPSHOT_FLAG_ENV_NAME) != "1":
        return
    started = time.perf_counter()
    try:
        _calculate_validation_household(country, application_name=application_name)
        # The container's log shows the calculation ran before the snapshot.
        sys.stderr.write(
            f"Warm-up household calculation before the {country.upper()} "
            f"snapshot took {time.perf_counter() - started:.1f} s\n"
        )
    except Exception:  # noqa: BLE001  # the hook only makes first calls faster
        logger.warning(
            "Warm-up household calculation failed before the %s snapshot; "
            "each restored container's first call does its one-time work itself",
            country.upper(),
            exc_info=True,
        )
    finally:
        # Free what the calculation allocated before Modal takes the snapshot.
        # policyengine-core's simulation objects refer to each other, so only
        # a collection frees them, and after a failure only once the handled
        # exception, whose traceback holds the calculation's frames, is gone.
        gc.collect()


def _calculate_validation_household(country: str, *, application_name: str) -> None:
    """Calculate the release validation's household; raise unless it succeeds."""
    from policyengine_simulation_contract.household_execution import (  # noqa: PLC0415  # Modal class body: loaded in the worker container, not at deploy time
        HouseholdWorkerIdentity,
        household_callable_name,
    )
    from policyengine_simulation_executor import (  # noqa: PLC0415  # Modal class body: loaded in the worker container, not at deploy time
        household_calculation,
        household_validation,
    )

    if country not in ("us", "uk"):
        msg = f"there is no household model for country {country!r}"
        raise ValueError(msg)
    request = household_validation.household_validation_request(
        country, year=datetime.now(UTC).year
    )
    worker = HouseholdWorkerIdentity(
        application_name=application_name,
        function_name=household_callable_name(country),
    )
    outcome = household_calculation.calculate_household(
        request, worker=worker, required_country=country
    )
    household_validation.check_household_validation(
        outcome.model_dump(mode="json"), request=request, worker=worker
    )
