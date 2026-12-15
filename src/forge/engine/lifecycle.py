"""Durable lifecycle workflow (DBOS backend).

Phase 0 skeleton: the stage sequence is real and durable, but each stage body is a placeholder that
records what it would do. Later phases replace the bodies with agent missions, test runs and gates;
the durability, idempotency and approval-wait mechanics stay exactly as proven here.

How durability works here:
  * each stage is a DBOS step: when it finishes, DBOS checkpoints its result in SQLite;
  * after a crash, DBOS re-runs the workflow and returns saved results for finished stages;
  * a stage interrupted mid-way re-runs. Its ledger write uses an idempotency key, so a re-run
    cannot create a duplicate record;
  * approvals are durable waits (`DBOS.recv`): the process can stop and resume while waiting.
"""
from __future__ import annotations

import os
from pathlib import Path

from dbos import DBOS, DBOSConfig

from forge.ledger.ledger import Ledger

WORKFLOW_VERSION = "lifecycle-v1"  # pinned: recovery must not depend on an incidental code hash
STAGES = ("intake", "triage", "understand", "contract", "plan", "test_design", "build", "verify", "readiness")

_home: Path | None = None


def forge_home() -> Path:
    if _home is not None:
        return _home
    return Path(os.environ.get("FORGE_HOME", Path.home() / ".forge-home"))


class EngineBusy(RuntimeError):
    """Another FORGE engine process owns this FORGE_HOME."""


_locks: dict[str, object] = {}   # resolved FORGE_HOME -> open, locked file handle (held for the process lifetime)


def _acquire_engine_lock(h: Path) -> None:
    """ONE engine process per FORGE_HOME. DBOS.launch() recovers every PENDING workflow of this executor, so a
    second process (even a status check) would re-execute a workflow that is still running elsewhere. The OS
    releases the lock when its holder dies, so crash recovery still works."""
    key = str(h.resolve())
    if key in _locks:
        return
    fh = open(h / "engine.lock", "a+")
    try:
        if os.name == "nt":
            import msvcrt
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fh.close()
        raise EngineBusy(f"another FORGE engine process is using {h} (see engine.lock); wait for it to finish "
                         f"instead of starting a second one, which would re-run its in-flight workflows") from None
    _locks[key] = fh


def init_engine(home: str | Path | None = None) -> None:
    global _home
    if home is not None:
        _home = Path(home)
    h = forge_home()
    h.mkdir(parents=True, exist_ok=True)
    _acquire_engine_lock(h)
    config: DBOSConfig = {
        "name": "forge",
        "system_database_url": f"sqlite:///{(h / 'engine.sqlite').as_posix()}",
        "application_version": WORKFLOW_VERSION,
        "log_level": os.environ.get("FORGE_ENGINE_LOG", "WARNING"),
    }
    DBOS(config=config)
    DBOS.launch()


def _ledger() -> Ledger:
    return Ledger(forge_home() / "ledger.sqlite")


def _maybe_crash(stage: str) -> None:
    """Fault injection for guarantee tests: hard-kill the process after the stage's side effect."""
    if os.environ.get("FORGE_CRASH_AT") == stage:
        os._exit(91)


@DBOS.step()
def run_stage(work_item: str, stage: str) -> dict:
    with _ledger() as led:
        e = led.append("stage.completed", "system:engine", work_item, {"stage": stage},
                       idempotency_key=f"{work_item}:{stage}:{WORKFLOW_VERSION}")
    _maybe_crash(stage)
    return {"stage": stage, "ledger_seq": e.seq}


@DBOS.workflow()
def lifecycle(work_item: str, require_approval: bool = False) -> dict:
    done = []
    for stage in STAGES:
        done.append(run_stage(work_item, stage))
    if require_approval:
        decision = DBOS.recv("approval", timeout_seconds=7 * 24 * 3600)  # durable wait, up to a week
        with _ledger() as led:
            led.append("approval.received", "system:engine", work_item, {"decision": decision},
                       idempotency_key=f"{work_item}:approval:{WORKFLOW_VERSION}")
        if decision != "approve":
            return {"work_item": work_item, "status": "rejected", "stages": done}
    return {"work_item": work_item, "status": "ready", "stages": done}


def start(work_item: str, require_approval: bool = False):
    from dbos import SetWorkflowID
    with SetWorkflowID(f"wi:{work_item}"):
        return DBOS.start_workflow(lifecycle, work_item, require_approval)


def resume_result(work_item: str, timeout_s: float = 60.0) -> dict:
    """After a restart DBOS recovers unfinished workflows automatically; this waits for the result."""
    return DBOS.retrieve_workflow(f"wi:{work_item}").get_result()


def approve(work_item: str, decision: str = "approve") -> None:
    DBOS.send(f"wi:{work_item}", decision, topic="approval")
