"""GUI helpers that need no display: the Tk-thread mailbox and the CSV replay loader.

Everything about talking to the board lives in ``elevator_sim.board``.
"""

from __future__ import annotations

import queue
import threading
from typing import Callable

from ..contract import ContractError, Request
from ..io_formats import read_requests


# --------------------------------------------------------------------------- threading helper
class UiQueue:
    """Run work off the UI thread; ``poll()`` (called from the Tk loop) delivers the results."""

    def __init__(self) -> None:
        self._done: queue.Queue[tuple[Callable, object, BaseException | None]] = queue.Queue()

    def submit(self, work: Callable[[], object], done: Callable[[object, BaseException | None], None]) -> None:
        def run() -> None:
            try:
                self._done.put((done, work(), None))
            except Exception as exc:  # noqa: BLE001 - handed to the callback
                self._done.put((done, None, exc))
        threading.Thread(target=run, daemon=True).start()

    def post(self, callback: Callable[[], None]) -> None:
        """Thread-safe: run ``callback()`` on the next ``poll()`` (the Tk thread)."""
        self._done.put((lambda _r, _e: callback(), None, None))

    def poll(self) -> None:
        while True:
            try:
                done, result, exc = self._done.get_nowait()
            except queue.Empty:
                return
            done(result, exc)


# --------------------------------------------------------------------------- CSV replay
class ReplayError(ValueError):
    """The requests file cannot be replayed; the message is meant for the user."""


def load_replay(path: str, floors: list[int]) -> list[Request]:
    """Read a contract ``requests.csv`` for the GUI; friendly errors, never a traceback."""
    try:
        reqs = read_requests(path, floors)
    except FileNotFoundError:
        raise ReplayError(f"File not found:\n{path}") from None
    except (OSError, UnicodeDecodeError) as exc:
        raise ReplayError(f"Cannot read the file:\n{exc}") from exc
    except ContractError as exc:
        raise ReplayError(f"Not a valid requests.csv for this building:\n{exc}\n\n"
                          "Expected header: request_id,time_s,src,dst (sorted by time_s). "
                          "Floors must exist in the building (use -b for another building).") from exc
    if not reqs:
        raise ReplayError("The file has a header but no requests.")
    return reqs
