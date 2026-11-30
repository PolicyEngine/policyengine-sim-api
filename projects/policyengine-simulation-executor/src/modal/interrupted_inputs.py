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

:func:`stop_fetching_inputs_if_interrupted` is called by a worker's input
function with the exception its input ended in. After a ``BaseException``
that is not an ``Exception``, it asks Modal to send the container no further
inputs, so the next input starts in a new container. Two endings keep the
container:

- an ordinary ``Exception``, which the worker's own code raised; and
- ``KeyboardInterrupt``, which is how Modal delivers a preemption: Modal shuts
  the container down itself and runs the input again in another one.

The worker calls it before it shuts down its call's observability runtime,
which removes the runtime's log handler, so a failed request's warning
reaches Cloud Logging.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from policyengine_simulation_observability.log_records import log_extra

if TYPE_CHECKING:
    from collections.abc import Callable

logger = logging.getLogger(__name__)


def stop_fetching_inputs_if_interrupted(
    ending: BaseException, stop_fetching_inputs: Callable[[], object]
) -> None:
    """Stop the container taking inputs if ``ending`` interrupted its input.

    ``ending`` is the exception the input ended in, which the caller raises
    again, unchanged, once this returns, so Modal records the input as it
    would have. ``stop_fetching_inputs`` is
    ``modal.experimental.stop_fetching_inputs``. It blocks until Modal has the
    request, so the container fetches no further input before this one ends.
    """
    if isinstance(ending, (Exception, KeyboardInterrupt)):
        return
    _request_stop(stop_fetching_inputs, ending)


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
