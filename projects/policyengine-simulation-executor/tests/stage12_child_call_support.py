"""Fake worker calls and invokers for Stage 12 coordinator tests."""

from __future__ import annotations

from dataclasses import dataclass


class FutureCall:
    def __init__(self, object_id, future):
        self.object_id = object_id
        self.future = future

    def get(self, *, timeout=None):
        return self.future.result(timeout=timeout)

    def cancel(self):
        self.future.cancel()


class RefusingDispatchInvoker:
    def __init__(self, dispatch_error):
        self.dispatch_error = dispatch_error
        self.events = []

    def spawn(self, request):
        role = request.simulation["role"]
        self.events.append(f"spawn:{role}")
        raise self.dispatch_error

    def restore(self, invocation_id):
        msg = f"unexpected restored invocation {invocation_id}"
        raise AssertionError(msg)


class TimeoutCall:
    def __init__(self, object_id):
        self.object_id = object_id
        self.cancelled = 0

    def get(self, *, timeout=None):
        msg = "contains sensitive timeout details"
        raise TimeoutError(msg)

    def cancel(self):
        self.cancelled += 1


class TimeoutInvoker:
    def __init__(self):
        self.events = []

    def spawn(self, request):
        # A report run's coordinator sends its simulation without an output
        # plan, which its worker plans.
        role = request.simulation["role"]
        self.events.append(f"spawn:{role}")
        return TimeoutCall(f"call-{role}")

    def restore(self, invocation_id):
        msg = f"unexpected restored invocation {invocation_id}"
        raise AssertionError(msg)


@dataclass(frozen=True)
class ChildCallScript:
    """What a scripted child call does when probed or cancelled.

    It returns ``result`` or raises ``wait_error`` once probed (``during_wait``
    runs first), and raises ``cancel_error`` when cancelled; with none set, it
    keeps running.
    """

    result: object = None
    wait_error: Exception | None = None
    cancel_error: Exception | None = None
    during_wait: object = None


class ScriptedChildCall:
    """A started child that keeps running unless the test scripts an outcome."""

    def __init__(self, object_id, *, clock=None, script=None):
        script = script or ChildCallScript()
        self.object_id = object_id
        self.clock = clock
        self.result = script.result
        self.wait_error = script.wait_error
        self.cancel_error = script.cancel_error
        self.during_wait = script.during_wait
        self.probed_at = []
        self.cancel_count = 0

    def get(self, *, timeout=None):
        self.probed_at.append(
            self.clock.monotonic() if self.clock is not None else None
        )
        if self.during_wait is not None:
            self.during_wait()
        if self.wait_error is not None:
            raise self.wait_error
        if self.result is not None:
            return self.result
        msg = "still running"
        raise TimeoutError(msg)

    def cancel(self):
        self.cancel_count += 1
        if self.cancel_error is not None:
            raise self.cancel_error


class ScriptedChildInvoker:
    def __init__(
        self,
        *,
        clock=None,
        results=None,
        wait_errors=None,
        cancel_errors=None,
        during_wait=None,
    ):
        self.clock = clock
        self.results = results or {}
        self.wait_errors = wait_errors or {}
        self.cancel_errors = cancel_errors or {}
        self.during_wait = during_wait or {}
        self.events = []
        self.calls = {}

    def spawn(self, request):
        role = request.simulation["role"]
        self.events.append(f"spawn:{role}")
        return self._call(role)

    def restore(self, invocation_id):
        role = invocation_id.removeprefix("call-")
        self.events.append(f"restore:{role}")
        return self._call(role)

    def _call(self, role):
        call = ScriptedChildCall(
            f"call-{role}",
            clock=self.clock,
            script=ChildCallScript(
                result=self.results.get(role),
                wait_error=self.wait_errors.get(role),
                cancel_error=self.cancel_errors.get(role),
                during_wait=self.during_wait.get(role),
            ),
        )
        self.calls[role] = call
        return call
