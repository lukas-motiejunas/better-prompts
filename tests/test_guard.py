"""The test suite must never reach the real Claude CLI (it costs money and needs auth).

The guard lives in conftest.py; this file proves it is armed.
"""

import subprocess

import pytest


def test_spawning_the_real_claude_cli_is_forbidden_in_tests():
    with pytest.raises(RuntimeError, match="real Claude CLI"):
        subprocess.run(["claude", "--version"], capture_output=True)


def test_spawning_claude_by_full_path_is_also_forbidden():
    with pytest.raises(RuntimeError, match="real Claude CLI"):
        subprocess.run([r"C:\Users\someone\.local\bin\claude.exe", "-p"], capture_output=True)


def test_other_processes_still_run():
    import sys

    out = subprocess.run([sys.executable, "-c", "print('ok')"], capture_output=True, text=True)
    assert out.stdout.strip() == "ok"


def test_a_quoted_string_command_with_spaces_in_the_path_is_forbidden():
    # A string command line on Windows: the quoted path contains a space.
    with pytest.raises(RuntimeError, match="real Claude CLI"):
        subprocess.run('"C:\\Program Files\\Claude\\claude.exe" -p hi', capture_output=True)
