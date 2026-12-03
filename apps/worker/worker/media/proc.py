"""Run a local program under cancellation, a deadline and a concurrency slot."""

from __future__ import annotations

import os
import signal
import subprocess
import threading
import time
from dataclasses import dataclass

from worker.ai.limits import provider_slot
from worker.engine.errors import RunCancelledError


class ProcessorError(Exception):
    """A local processor failed (non-zero exit, timeout, missing binary)."""


class ProcessorUnavailableError(ProcessorError):
    """The program or its model file is not installed on this worker. Permanent."""


@dataclass
class Completed:
    stdout: bytes
    stderr: bytes
    duration_ms: int


def _limit_memory(limit_mb: int):  # type: ignore[no-untyped-def]
    """preexec_fn: cap the child's address space (Linux; best effort elsewhere).

    A malformed or hostile input then makes the *child* fail with MemoryError
    instead of pushing the worker host into the OOM killer (audit M-1)."""
    def apply() -> None:
        try:
            import resource

            limit = limit_mb * 1024 * 1024
            resource.setrlimit(resource.RLIMIT_AS, (limit, limit))
        except (ImportError, ValueError, OSError):
            pass  # macOS does not enforce RLIMIT_AS; the pixel caps still apply
    return apply


def run_cancellable(args: list[str], *, slot: str, timeout_s: float,
                    cancel: threading.Event | None = None, stdin: bytes | None = None,
                    slot_timeout_s: float = 600.0, memory_limit_mb: int | None = None) -> Completed:
    """Run ``args`` (no shell). Waits for a ``slot`` (e.g. "whisper": at most
    WHISPER_MAX_CONCURRENCY at once per worker), then kills the process group
    if ``cancel`` is set or ``timeout_s`` passes. ``memory_limit_mb`` caps the
    child's address space where the OS supports it."""
    with provider_slot(slot, slot_timeout_s):
        if cancel is not None and cancel.is_set():
            raise RunCancelledError(f"run cancelled before {slot} started")
        start = time.monotonic()
        try:
            proc = subprocess.Popen(  # noqa: S603 - fixed argv, no shell
                args, stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True,
                preexec_fn=_limit_memory(memory_limit_mb) if memory_limit_mb else None)  # noqa: PLW1509
        except FileNotFoundError:
            raise ProcessorUnavailableError(f"{os.path.basename(args[0])} is not installed") from None
        out: dict[str, bytes] = {}

        def pump() -> None:
            o, e = proc.communicate(stdin)
            out["stdout"], out["stderr"] = o, e

        reader = threading.Thread(target=pump, daemon=True)
        reader.start()
        deadline = start + timeout_s
        while reader.is_alive():
            reader.join(0.1)
            if not reader.is_alive():
                break
            if cancel is not None and cancel.is_set():
                _kill(proc)
                reader.join(5)
                raise RunCancelledError(f"run cancelled during {slot}")
            if time.monotonic() > deadline:
                _kill(proc)
                reader.join(5)
                raise ProcessorError(f"{slot} exceeded {timeout_s:.0f} s")
        duration_ms = int((time.monotonic() - start) * 1000)
        if proc.returncode != 0:
            tail = (out.get("stderr") or b"").decode(errors="replace").strip().splitlines()[-1:]
            raise ProcessorError(f"{slot} exited with {proc.returncode}: {tail[0][:200] if tail else ''}")
        return Completed(out.get("stdout", b""), out.get("stderr", b""), duration_ms)


def _kill(proc: subprocess.Popen) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        proc.kill()
