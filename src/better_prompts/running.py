"""Running CLI calls: who is running, and how a run is cancelled.

AXIOMS (tests/test_running.py, tests/test_app.py):
- A cancel kills ONE exact PID, the CLI child that this run spawned and attached here, plus
  that process's descendants (`taskkill /PID <pid> /T /F` on Windows; on POSIX the child
  leads its own process group). Nothing is ever killed by name, and nothing is killed that
  this run did not start.
- Known limit of /T: Windows finds descendants by parent PID, so a grandchild whose own
  parent had ALREADY exited is not reached. The CLI child is alive while we kill it, so its
  direct children are found.
- A cancel that lands before the process exists is remembered: `attach` kills it at once.
- One run per session at a time (the page can only start one; the server refuses a second
  so that a cancel can never hit the wrong run).
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
import time


class Cancelled(Exception):
    """The owner cancelled the run. Deliberately NOT an EngineError: code that turns engine
    failures into a 502, or a failed Deep audit into an `audit_error`, must not swallow it."""


def kill_tree(pid: int) -> None:
    if type(pid) is not int or pid <= 0:  # `type is`, not isinstance: True is not a PID
        raise ValueError(f"not a PID: {pid!r}")
    if sys.platform == "win32":
        subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            capture_output=True,
            creationflags=subprocess.CREATE_NO_WINDOW,
            timeout=30,
        )
    else:
        try:
            os.killpg(pid, signal.SIGKILL)  # the child was started with start_new_session=True
        except ProcessLookupError:
            pass


class CallControl:
    """Shared by the thread running a pass and the request that cancels it."""

    def __init__(self, *, kind: str = "pass", mode: str = "fast", killer=kill_tree):
        self.kind, self.mode = kind, mode
        self.started_at = time.time()
        self._killer = killer
        self._lock = threading.Lock()
        self.pid: int | None = None  # the CLI process running right now, if any
        self.killed: list[int] = []
        self.cancelled = False

    def attach(self, pid: int) -> None:
        with self._lock:
            self.pid = pid
            kill_now = self.cancelled
            if kill_now:
                self.killed.append(pid)
        if kill_now:
            self._killer(pid)

    def detach(self, pid: int) -> None:
        with self._lock:
            if self.pid == pid:
                self.pid = None

    def cancel(self) -> int | None:
        """Mark cancelled and kill the running CLI process (and its children). Returns its PID."""
        with self._lock:
            self.cancelled = True
            pid = self.pid
            if pid is not None and pid not in self.killed:
                self.killed.append(pid)
            else:
                pid = None
        if pid is not None:
            self._killer(pid)
        return pid

    def raise_if_cancelled(self) -> None:
        if self.cancelled:
            raise Cancelled("Cancelled by you.")

    def to_dict(self) -> dict:
        return {"kind": self.kind, "mode": self.mode, "pid": self.pid, "cancelled": self.cancelled,
                "seconds": round(time.time() - self.started_at, 1)}


class RunRegistry:
    """The runs in progress, by session. Lives as long as the server process."""

    def __init__(self):
        self._lock = threading.Lock()
        self._runs: dict[int, CallControl] = {}

    def begin(self, session_id: int, *, kind: str, mode: str) -> CallControl:
        with self._lock:
            if session_id in self._runs:
                raise ValueError("A pass is already running in this session; wait for it or cancel it.")
            control = self._runs[session_id] = CallControl(kind=kind, mode=mode)
            return control

    def end(self, session_id: int, control: CallControl) -> None:
        with self._lock:
            if self._runs.get(session_id) is control:
                del self._runs[session_id]

    def get(self, session_id: int) -> CallControl | None:
        with self._lock:
            return self._runs.get(session_id)

    def cancel(self, session_id: int) -> CallControl | None:
        control = self.get(session_id)
        if control is not None:
            control.cancel()
        return control
