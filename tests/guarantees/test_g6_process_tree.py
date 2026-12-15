"""GUARANTEE G6: a timed-out command leaves no orphaned child processes behind.

Found on the first real repository: a test suite spawned uvicorn servers; killing only the parent left
them holding ports, which made the NEXT run fail in confusing ways.
"""
import subprocess
import sys
import time

import pytest

from forge.procs import run_tree

pytestmark = pytest.mark.guarantee

PARENT = r"""
import subprocess, sys, time
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
open(sys.argv[1], "w").write(str(child.pid))
time.sleep(120)
"""


def _alive(pid: int) -> bool:
    if sys.platform == "win32":
        out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True).stdout
        return str(pid) in out
    import os
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def test_timeout_kills_grandchildren(tmp_path):
    pidfile = tmp_path / "child.pid"
    r = run_tree([sys.executable, "-c", PARENT, str(pidfile)], timeout_s=6)
    assert r.timed_out
    child = int(pidfile.read_text())
    deadline = time.time() + 10
    while _alive(child) and time.time() < deadline:
        time.sleep(0.5)
    assert not _alive(child), f"orphan child {child} survived the timeout"


def test_normal_completion_returns_output():
    r = run_tree([sys.executable, "-c", "print('ok')"], timeout_s=30)
    assert r.returncode == 0 and r.stdout.strip() == "ok" and not r.timed_out
