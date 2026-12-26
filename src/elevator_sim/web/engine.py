"""The one thread that owns the simulation; HTTP threads talk to it through a command queue."""

from __future__ import annotations

import logging
import queue
import threading
import time
from collections import deque
from concurrent.futures import Future
from typing import Callable, TypeVar

from .connect import ConnectionWizard
from .controller import SimController

log = logging.getLogger(__name__)
T = TypeVar("T")

TICK_S = 1 / 30
PUBLISH_S = 1 / 20
IDLE_PAUSE_S = 5.0
REFRESH_S = 1.0             # an idle page still gets the round trip time


class Subscriber:
    """One open page: the latest state only, plus a bounded backlog of events (a slow tab never blocks)."""

    def __init__(self) -> None:
        self._ready = threading.Condition()
        self._state: dict | None = None
        self._events: deque[tuple[str, dict]] = deque(maxlen=400)
        self.closed = False

    def publish(self, events: list[tuple[str, dict]], state: dict | None) -> None:
        """Queue events and replace the unsent state."""
        with self._ready:
            self._events.extend(events)
            if state is not None:
                self._state = state
            self._ready.notify_all()

    def get(self, timeout: float) -> list[tuple[str, dict]]:
        """Everything unsent, waiting up to ``timeout`` seconds for something."""
        with self._ready:
            self._ready.wait_for(lambda: self._events or self._state is not None or self.closed, timeout)
            items = list(self._events)
            self._events.clear()
            if self._state is not None:
                items.append(("state", self._state))
                self._state = None
            return items

    def close(self) -> None:
        """Wake the reader for good."""
        with self._ready:
            self.closed = True
            self._ready.notify_all()


class Engine(threading.Thread):
    """Runs commands, advances the simulation and publishes snapshots."""

    def __init__(self, make_controller: Callable[["Engine"], SimController]) -> None:
        super().__init__(daemon=True, name="sim-engine")
        self._commands: queue.Queue[tuple[Callable, Future]] = queue.Queue()
        self._subscribers: list[Subscriber] = []
        self._lock = threading.Lock()
        self._halted = threading.Event()
        self._empty_since: float | None = None
        self.wizard: ConnectionWizard | None = None     # set by ``make_controller`` when a board can be reached
        self.controller = make_controller(self)

    def submit(self, fn: Callable[[], T]) -> "Future[T]":
        """Run ``fn()`` on the engine thread."""
        future: Future = Future()
        self._commands.put((fn, future))
        return future

    def subscribe(self) -> Subscriber:
        """A new listener; it receives ``hello`` and the current state first."""
        subscriber = Subscriber()

        def register() -> None:
            events = [("hello", self.controller.hello())]
            if self.wizard is not None:
                events.append(("link", self.wizard.state()))
            subscriber.publish(events, self.controller.snapshot())
            with self._lock:
                self._subscribers.append(subscriber)
                self._empty_since = None
        self.submit(register)
        return subscriber

    def unsubscribe(self, subscriber: Subscriber) -> None:
        """Forget a closed page."""
        with self._lock:
            if subscriber in self._subscribers:
                self._subscribers.remove(subscriber)
            if not self._subscribers:
                self._empty_since = time.monotonic()

    def stop(self) -> None:
        """End the thread, release the allocator and wake every listener."""
        self._halted.set()
        if self.is_alive():
            self.join(5)
        self.controller.close()
        with self._lock:
            for subscriber in self._subscribers:
                subscriber.close()

    def run(self) -> None:
        last = published = time.monotonic()
        while not self._halted.is_set():
            dirty = self._run_commands(last + TICK_S)
            now = time.monotonic()
            try:
                self._pause_if_unwatched(now)
                if self.wizard is not None:
                    self.wizard.tick()
                self.controller.tick(now - last)
                events = self.controller.drain_events()
                if self.wizard is not None and self.wizard.view.changed:
                    events.append(("link", self.wizard.state()))
                due = PUBLISH_S if self.controller.running else REFRESH_S
                if dirty or events or now - published >= due:
                    self._publish(events)
                    published = now
            except Exception:  # noqa: BLE001 - the thread must survive; the error is logged
                log.exception("engine tick failed")
                self.controller.running = False
            last = now

    def _run_commands(self, deadline: float) -> bool:
        """Run queued commands until ``deadline``; returns True if any ran."""
        ran = False
        while True:
            try:
                fn, future = self._commands.get(timeout=max(0.0, deadline - time.monotonic()))
            except queue.Empty:
                return ran
            try:
                future.set_result(fn())
            except Exception as exc:  # noqa: BLE001 - delivered to the caller
                future.set_exception(exc)
            ran = True
            deadline = min(deadline, time.monotonic())

    def _pause_if_unwatched(self, now: float) -> None:
        if self._empty_since is not None and now - self._empty_since > IDLE_PAUSE_S:
            self.controller.running = False

    def _publish(self, events: list[tuple[str, dict]]) -> None:
        with self._lock:
            subscribers = list(self._subscribers)
        if subscribers:
            state = self.controller.snapshot()
            for subscriber in subscribers:
                subscriber.publish(events, state)
