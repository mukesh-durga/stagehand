"""Deterministic fault injection for crash-recovery tests and benchmarks.

Named points are compiled into the worker's execution path. They are inert
unless armed:

* in-process (tests):  ``faults.arm("after_checkpoint")`` makes the next hit
  raise ``InjectedCrash``, a ``BaseException`` that bypasses every
  ``except Exception`` handler, simulating the process dying at that point;
* in a subprocess (benchmarks): ``STAGEHAND_FAULTS="after_checkpoint:exit@2"``
  (``@2`` = skip the first two hits)
  makes the point call ``os._exit(137)``, a real abrupt process death with no
  cleanup, finally-blocks or acknowledgements.

Points: after_acquire, before_node_execute, after_node_execute (model/tool
returned, checkpoint not yet written), after_checkpoint, before_complete,
after_complete_before_ack.
"""

from __future__ import annotations

import os
import threading
import time

POINTS = {
    "after_acquire",
    "before_node_execute",
    "after_node_execute",
    "after_checkpoint",
    "before_complete",
    "after_terminal_commit",
    "after_complete_before_ack",
}


class InjectedCrash(BaseException):
    """Simulated process death at a named fault point."""


_lock = threading.Lock()
# point -> [action, remaining fires, hits to skip first]
# action: crash | exit | sleep:<ms>
_armed: dict[str, list] = {}


def arm(point: str, *, action: str = "crash", times: int = 1, skip: int = 0) -> None:
    """Fire ``action`` at ``point`` ``times`` times, after letting ``skip`` hits pass."""
    if point not in POINTS:
        raise ValueError(f"unknown fault point {point!r}")
    with _lock:
        _armed[point] = [action, times, skip]


def disarm_all() -> None:
    with _lock:
        _armed.clear()


def _load_env() -> None:
    spec = os.environ.get("STAGEHAND_FAULTS", "").strip()
    for item in filter(None, (s.strip() for s in spec.split(","))):
        point, _, action = item.partition(":")
        if point in POINTS:
            # "point:action" or "point:action@skip"
            act, _, skip = (action or "crash").partition("@")
            _armed[point] = [act or "crash", 1, int(skip or 0)]


def hit(point: str) -> None:
    with _lock:
        entry = _armed.get(point)
        if entry is None:
            return
        if entry[2] > 0:
            entry[2] -= 1
            return
        action, remaining = entry[0], entry[1]
        if remaining <= 1:
            _armed.pop(point, None)
        else:
            entry[1] = remaining - 1
    if action == "exit":
        os._exit(137)
    if action.startswith("sleep:"):
        time.sleep(int(action.split(":", 1)[1]) / 1000)
        return
    raise InjectedCrash(point)


_load_env()
