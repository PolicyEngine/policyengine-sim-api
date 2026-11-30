"""Stop a worker container taking inputs after an input is interrupted partway.

Modal runs a worker container's inputs one after another in one Python
process. Modal cancels an input by raising ``modal.exception.InputCancellation``,
a ``BaseException`` that is not an ``Exception``, at whatever statement the
input is running. When that statement is part of an import, the process can be
left with a module half set up: Python discards the module it was importing,
but keeps that module's submodules that had finished, and they still refer to
the discarded module. Every later input on the container can then fail. On
2026-11-21 a US segment container failed its next two inputs with
``module 'policyengine_core.parameters' has no attribute 'ParameterNode'``,
after a cancellation stopped its import of the US model.

:func:`stop_fetching_inputs_after_interruption` wraps a worker's whole input
function. After an input ends in a ``BaseException`` that is not an
``Exception``, it asks Modal to send the container no further inputs, so the
next input starts in a new container. Two endings keep the container:

- an ordinary ``Exception``, which the worker's own code raised; and
- ``KeyboardInterrupt``, which is how Modal delivers a preemption: Modal shuts
  the container down itself and runs the input again in another one.

The wrapper covers the call's observability setup and shutdown too: the first
input of a container restored from the memory snapshot imports the telemetry
libraries while it sets up its observability. So the request is made after the
call's observability runtime has shut down, or before it started, and a failed
request's warning reaches the container's standard error, which Modal's logs
attribute to the call, rather than Cloud Logging.
"""

from __future__ import annotations

import functools
import logging
from typing import TYPE_CHECKING

from policyengine_simulation_observability.log_records import log_extra

if TYPE_CHECKING:
    from collections.abc import Callable

logger = logging.getLogger(__name__)


def stop_fetching_inputs_after_interruption[**Parameters, Result](
    stop_fetching_inputs: Callable[[], object],
) -> Callable[[Callable[Parameters, Result]], Callable[Parameters, Result]]:
    """Return a decorator that stops the container after an interrupted input.

    ``stop_fetching_inputs`` is ``modal.experimental.stop_fetching_inputs``.
    It blocks until Modal has the request, so the container fetches no
    further input before this one ends. The wrapped function then raises the
    input's own exception, unchanged, so Modal records the input as it would
    have.
    """

    def decorate(
        run_input: Callable[Parameters, Result],
    ) -> Callable[Parameters, Result]:
        @functools.wraps(run_input)
        def run_input_then_stop_if_interrupted(
            *args: Parameters.args, **kwargs: Parameters.kwargs
        ) -> Result:
            try:
                return run_input(*args, **kwargs)
            except (Exception, KeyboardInterrupt):
                raise
            except BaseException as interruption:
                _request_stop(stop_fetching_inputs, interruption)
                raise

        return run_input_then_stop_if_interrupted

    return decorate


def _request_stop(
    stop_fetching_inputs: Callable[[], object], interruption: BaseException
) -> None:
    """Ask Modal to send no further inputs; log a request that fails."""
    interruption_name = type(interruption).__name__
    try:
        stop_fetching_inputs()
    except Exception:  # noqa: BLE001  # the input still ends in its own interruption
        logger.warning(
            "An input ended in %s, and the request that this container take no "
            "further inputs failed, so it may take another input",
            interruption_name,
            exc_info=True,
            extra=log_extra(interruption=interruption_name),
        )
