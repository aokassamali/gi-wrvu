"""Handle SIGINT at an optimizer or scoring boundary, never halfway through a step."""

import os
import signal
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from datetime import UTC, datetime

_pending = ContextVar("sweep_pause", default=False)


class Paused(Exception):
    """Stop the whole sweep without treating the current reader as a failure."""


def requested():
    return _pending.get()


@contextmanager
def interruptible():
    def request(signum, frame):
        # A second interrupt uses the OS default even while writing a checkpoint.
        signal.signal(signum, signal.SIG_DFL)
        _pending.set(True)
        with suppress(OSError):
            os.write(
                2,
                b"Pause requested. Finishing this step. Press Ctrl+C again to exit immediately.\n",
            )

    previous = signal.signal(signal.SIGINT, request)
    token = _pending.set(False)
    try:
        yield
    finally:
        signal.signal(signal.SIGINT, previous)
        _pending.reset(token)


def boundary(state, phase, position, write, *, mode=None):
    """Write progress. Also handle an interrupt that arrived during the write."""
    if not requested():
        write()
        if not requested():
            return
    event = {
        "time": datetime.now(UTC).isoformat(),
        "phase": phase,
        "position": position,
    }
    if mode:
        event["mode"] = mode
    state.setdefault("pauses", []).append(event)
    write()
    raise Paused(
        f"Paused {state.get('reader', 'sweep')} during {phase} at {position} notes. Rerun the same command to resume."
    )
