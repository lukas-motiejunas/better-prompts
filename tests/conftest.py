"""Shared test fixtures.

AXIOM: tests never call the real Claude CLI. Every test uses FakeEngine or a fake
runner. The autouse guard below makes a mistake fail loudly instead of silently
spending money: any attempt to spawn a process whose executable is named
`claude` raises RuntimeError.
"""

from __future__ import annotations

import os
import subprocess

import pytest

_RealPopen = subprocess.Popen


def _executable_name(args) -> str:
    if isinstance(args, (str, bytes, os.PathLike)):
        line = os.fsdecode(args).strip()
        # A string command line: the executable is the first token, which may be
        # a quoted path containing spaces ("C:\Program Files\...\claude.exe" -p).
        if line.startswith('"'):
            first = line[1:].split('"', 1)[0]
        else:
            first = line.split()[0] if line else line
    else:
        first = os.fsdecode(args[0]).strip().strip('"')
    return os.path.basename(first).lower()


class _GuardedPopen(_RealPopen):
    def __init__(self, args, *a, **kw):
        name = _executable_name(args)
        if name in {"claude", "claude.exe", "claude.cmd"}:
            raise RuntimeError(
                "Tests must not spawn the real Claude CLI; use FakeEngine or a fake runner."
            )
        super().__init__(args, *a, **kw)


@pytest.fixture(autouse=True)
def _forbid_real_claude_cli(monkeypatch):
    monkeypatch.setattr(subprocess, "Popen", _GuardedPopen)
    yield
