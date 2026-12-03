"""One observability runtime for the whole Modal container a function runs in.

The v2 app's household functions (``calculate_household_us`` and
``calculate_household_uk``) answer in a few seconds. Building a runtime at the
start of each call and shutting it down before answering, as the v2 app's
other functions do, added about 2.8 s to a warm US household call on
production (measured on 2026-12-02): the shutdown waits up to 2 s for the
call's logs to be written to Cloud Logging and up to 3 s for its spans and
metrics to be exported, and each new runtime builds its Cloud Logging client
and OpenTelemetry exporters again.

A ``ContainerObservability`` builds the runtime at the container's first call
and keeps it for the calls after. The kept runtime sends from background
threads, without holding any call's answer: logs as they arrive (its log
thread reads its queue every 0.2 s), spans every 5 s and metrics every 60 s,
the policyengine-observability 3.0.7 defaults. Python's exit handlers shut it
down, sending what is left, when Modal stops the container: Modal 1.6.4's
container entrypoint returns from ``main`` on a normal stop, so Python exits
normally. A container that ends without a normal exit (out of memory, a crash,
or a forced stop) loses what was still queued.
"""

from __future__ import annotations

import atexit
import threading
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable

    from policyengine_observability import ObservabilityRuntime


class ContainerObservability:
    """Builds the container's observability runtime at its first call, then keeps it.

    Keep one at module level for each function: a Modal container serves one
    function, so its state is the container's. Call ``runtime`` inside a
    function call, never in a memory snapshot hook: a runtime built before a
    snapshot holds threads and connections the restored container doesn't
    have.
    """

    def __init__(self, build: Callable[[], ObservabilityRuntime]) -> None:
        """Keep ``build``, which returns a new runtime; build nothing yet."""
        self._build = build
        self._lock = threading.Lock()
        self._runtime: ObservabilityRuntime | None = None

    def runtime(self) -> ObservabilityRuntime:
        """Return the container's runtime, building it if no call has yet.

        The runtime built is registered once to shut down when Python exits,
        and no call shuts it down. A build that raises keeps nothing, so the
        next call builds again.
        """
        with self._lock:
            if self._runtime is None:
                runtime = self._build()
                atexit.register(runtime.shutdown)
                self._runtime = runtime
            return self._runtime
