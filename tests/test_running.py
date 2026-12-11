"""Cancelling a running CLI call: the exact PID and its descendants are killed, nothing else.

These tests spawn REAL processes (Python, never `claude`; the conftest guard still holds):
a parent that starts a child and both sleep. That is the shape that leaves an orphan when
only the direct child is killed, and the shape that makes Windows' `communicate()` hang
until the orphan exits (the grandchild still holds the stdout pipe).
"""

import ctypes
import subprocess
import sys
import threading
import time

import pytest

from better_prompts.running import CallControl, Cancelled, RunRegistry, kill_tree
from better_prompts.engine import subprocess_runner

# The parent prints nothing until it has written the child's PID to a file, then sleeps.
TREE = r"""
import subprocess, sys, time, pathlib
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(%(child_s)d)"])
pathlib.Path(sys.argv[1]).write_text(str(child.pid))
time.sleep(%(parent_s)d)
"""


def alive(pid: int) -> bool:
    if sys.platform != "win32":
        import os

        try:
            os.kill(pid, 0)
        except OSError:
            return False
        return True
    PROCESS_QUERY_LIMITED_INFORMATION, STILL_ACTIVE = 0x1000, 259
    k32 = ctypes.windll.kernel32
    h = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        return False
    try:
        code = ctypes.c_ulong()
        k32.GetExitCodeProcess(h, ctypes.byref(code))
        return code.value == STILL_ACTIVE
    finally:
        k32.CloseHandle(h)


def wait_for(cond, timeout=15.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if cond():
            return True
        time.sleep(0.05)
    return False


def start_tree(tmp_path, control, *, child_s=40, parent_s=40, timeout=60):
    pidfile = tmp_path / "child.pid"
    script = tmp_path / "tree.py"
    script.write_text(TREE % {"child_s": child_s, "parent_s": parent_s})
    box = {}

    def run():
        t0 = time.perf_counter()
        try:
            box["result"] = subprocess_runner([sys.executable, str(script), str(pidfile)], input="", cwd=str(tmp_path),
                                              timeout=timeout, env=None, control=control)
        except BaseException as e:  # noqa: BLE001 - the test inspects it
            box["error"] = e
        box["seconds"] = time.perf_counter() - t0

    th = threading.Thread(target=run, daemon=True)
    th.start()
    assert wait_for(lambda: pidfile.exists() and pidfile.read_text().strip()), "the tree never started"
    return th, box, int(pidfile.read_text())


def test_cancel_kills_the_cli_process_and_its_children_by_pid(tmp_path):
    control = CallControl()
    th, box, child_pid = start_tree(tmp_path, control)
    parent_pid = control.pid
    assert parent_pid and alive(parent_pid) and alive(child_pid)

    assert control.cancel() == parent_pid
    th.join(15)
    assert not th.is_alive(), "the runner did not return after the cancel"
    assert isinstance(box.get("error"), Cancelled)
    assert box["seconds"] < 15
    assert wait_for(lambda: not alive(parent_pid) and not alive(child_pid), 5), "an orphan survived"
    assert control.killed == [parent_pid]


def test_a_timeout_also_kills_the_whole_tree_without_waiting_for_the_orphan(tmp_path):
    """subprocess.run's timeout kills only the direct child; on Windows it then waits for the
    pipe, which the orphan holds open for its whole life (measured: a hang, then an orphan)."""
    control = CallControl()
    th, box, child_pid = start_tree(tmp_path, control, child_s=40, parent_s=40, timeout=2)
    parent_pid = control.pid
    th.join(20)
    assert not th.is_alive()
    assert isinstance(box.get("error"), TimeoutError)
    assert box["seconds"] < 12
    assert wait_for(lambda: not alive(parent_pid) and not alive(child_pid), 5), "an orphan survived the timeout"


def test_a_cancel_that_arrives_before_the_process_starts_kills_it_at_once(tmp_path):
    control = CallControl()
    assert control.cancel() is None  # nothing to kill yet
    t0 = time.perf_counter()
    with pytest.raises(Cancelled):
        subprocess_runner([sys.executable, "-c", "import time; time.sleep(30)"], input="", cwd=str(tmp_path),
                          timeout=60, env=None, control=control)
    assert time.perf_counter() - t0 < 10
    assert control.killed and not alive(control.killed[0])


def test_a_normal_run_is_unaffected_and_forgets_its_pid(tmp_path):
    control = CallControl()
    code, out, _ = subprocess_runner([sys.executable, "-c", "import sys; print(sys.stdin.read().upper())"],
                                     input="héllo", cwd=str(tmp_path), timeout=30, env=None, control=control)
    assert (code, out.strip()) == (0, "HÉLLO")
    assert control.pid is None and control.killed == []


def test_kill_tree_refuses_a_nonsense_pid():
    for bad in (0, -1, None, True):
        with pytest.raises(ValueError):
            kill_tree(bad)


def test_the_registry_allows_one_run_per_session_and_cancels_only_that_one():
    reg = RunRegistry()
    a = reg.begin(1, kind="pass", mode="fast")
    b = reg.begin(2, kind="pass", mode="deep")
    with pytest.raises(ValueError, match="already running"):
        reg.begin(1, kind="rewrite", mode="fast")
    assert reg.get(1) is a and reg.get(3) is None
    assert reg.cancel(1) is a and a.cancelled and not b.cancelled
    reg.end(1, a)
    assert reg.get(1) is None
    reg.end(1, a)  # ending twice is harmless
    assert reg.cancel(1) is None
    assert reg.get(2) is b


def test_raise_if_cancelled():
    c = CallControl()
    c.raise_if_cancelled()
    c.cancel()
    with pytest.raises(Cancelled):
        c.raise_if_cancelled()
