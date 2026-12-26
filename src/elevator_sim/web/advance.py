"""Move a simulation forward in time without ever blocking on a slow board."""

from __future__ import annotations

from typing import Callable

from ..dispatch.remote import RemoteAllocator
from ..simulator import Simulation


def advance(sim: Simulation, remote: RemoteAllocator | None, target: float,
            halt: Callable[[], bool] | None = None) -> bool:
    """Process events up to ``target``; returns True while a board answer is still pending.

    With an asynchronous board allocator, simulated time stands still in front of each request until
    its answer is back, so the result equals a blocking run. ``halt()`` is checked before every
    event; when it is true the clock stays at the last processed event.
    """
    if remote is not None:
        error = remote.take_error()
        if error is not None:
            raise error
    while sim.next_event_time() <= target:
        if halt is not None and halt():
            return False
        request = sim.next_request()
        if request is not None and remote is not None:
            if remote.request_state(request.request_id) == "none":
                remote.begin_request(request)
            if remote.request_state(request.request_id) == "pending":
                return True
            failure = remote.request_failure(request.request_id)
            if failure is not None:     # raise before stepping: the request stays pending, nothing is half done
                raise failure
        sim.step()
    if halt is None or not halt():
        sim.advance_to(target)
    return False
