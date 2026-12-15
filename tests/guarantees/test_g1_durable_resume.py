"""GUARANTEE G1: a crash never loses finished work and never duplicates recorded side effects.

Each test hard-kills a real FORGE process (os._exit) right after a stage's side effect but before DBOS
checkpoints it (the worst moment), restarts FORGE in a NEW process, and checks:
  * the workflow completes;
  * every stage is recorded exactly once in the ledger (idempotency held during the re-run);
  * the ledger hash chain is intact.
Also proves a human-approval wait survives a process being killed while waiting.
"""
import json
import os
import subprocess
import sys
import time

import pytest

from forge.engine.lifecycle import STAGES
from forge.ledger.ledger import Ledger

pytestmark = pytest.mark.guarantee

RUN = """
import json, sys
from forge.engine import lifecycle
lifecycle.init_engine(sys.argv[1])
wi, mode = sys.argv[2], sys.argv[3]
if mode == "start":
    h = lifecycle.start(wi, require_approval=(sys.argv[4] == "1"))
    print(json.dumps(h.get_result()))
elif mode == "resume":
    print(json.dumps(lifecycle.resume_result(wi)))
elif mode == "approve":
    lifecycle.approve(wi, "approve")
    print(json.dumps(lifecycle.resume_result(wi)))
"""


def _py(home, wi, mode, approval="0", crash_at=None, timeout=120, background=False):
    env = {**os.environ, "FORGE_ENGINE_LOG": "ERROR"}
    env.pop("FORGE_CRASH_AT", None)
    if crash_at:
        env["FORGE_CRASH_AT"] = crash_at
    args = [sys.executable, "-c", RUN, str(home), wi, mode, approval]
    if background:
        return subprocess.Popen(args, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    return subprocess.run(args, env=env, capture_output=True, text=True, timeout=timeout)


def _stage_records(home, wi):
    with Ledger(home / "ledger.sqlite") as led:
        assert led.verify().ok
        return [e.payload["stage"] for e in led.entries(subject=wi, kind="stage.completed")]


@pytest.mark.parametrize("crash_at", ["intake", "contract", "build", "readiness"])
def test_crash_then_resume_exactly_once(tmp_path, crash_at):
    home, wi = tmp_path / "home", f"VL-{crash_at}"
    first = _py(home, wi, "start", crash_at=crash_at)
    assert first.returncode == 91, first.stderr[-2000:]           # really crashed
    done_before = _stage_records(home, wi)
    assert done_before[-1] == crash_at                            # side effect happened before the crash
    second = _py(home, wi, "resume")
    assert second.returncode == 0, second.stderr[-2000:]
    result = json.loads(second.stdout.strip().splitlines()[-1])
    assert result["status"] == "ready"
    records = _stage_records(home, wi)
    assert records == list(STAGES), records                      # each stage exactly once, in order


def test_approval_wait_survives_process_death(tmp_path):
    home, wi = tmp_path / "home", "VL-approval"
    p = _py(home, wi, "start", approval="1", background=True)
    deadline = time.time() + 90
    while time.time() < deadline:                                 # wait until it is parked waiting for a human
        if (home / "ledger.sqlite").exists() and "readiness" in _stage_records(home, wi):
            break
        time.sleep(0.5)
    time.sleep(1.0)
    p.kill(); p.wait(timeout=30)                                  # nobody is running any more
    approved = _py(home, wi, "approve")
    assert approved.returncode == 0, approved.stderr[-2000:]
    assert json.loads(approved.stdout.strip().splitlines()[-1])["status"] == "ready"
    assert _stage_records(home, wi) == list(STAGES)
