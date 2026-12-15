"""Run one agent mission safely.

    1. fresh git worktree on a mission branch from HEAD (no secrets, logs or archives are checked out);
    2. invoke the AgentRuntime with the mission brief (cwd = worktree, credentials stripped from env);
    3. collect EXACTLY what changed (tracked + untracked) and run the diff audit (with the repo's test literals);
    4. if not voided: commit to the mission branch (never to the main branch) as evidence for later gates;
    5. record everything on the project ledger; remove the worktree.

The agent never merges anything. Merging happens only after gates pass on evidence (later stage).
"""
from __future__ import annotations

import subprocess
import time
from typing import Callable
from dataclasses import dataclass, field
from pathlib import Path

from forge.home import ProjectHome
from forge.ledger.ledger import Ledger
from forge.missions.audit import AuditReport, audit, changes_from_git, repo_test_literals
from forge.onboarding.baseline import parse_pytest
from forge.procs import run_tree
from forge.runtimes.base import AgentRuntime, Mission, MissionResult


@dataclass
class MissionReport:
    mission: Mission
    result: MissionResult
    audit: AuditReport | None = None
    branch: str = ""
    base_commit: str = ""
    mission_commit: str | None = None
    changed_files: list[str] = field(default_factory=list)
    tests: dict | None = None

    @property
    def accepted(self) -> bool:
        tests_ok = self.tests is None or (
            self.tests["failed"] == 0 and self.tests["errors"] == 0 and self.tests["passed"] > 0
            and self.tests.get("exit_code") == 0 and not self.tests.get("timed_out"))
        return self.result.status == "completed" and self.audit is not None and not self.audit.voided \
            and bool(self.changed_files) and tests_ok


def _git(cwd: Path, *args: str, check: bool = True) -> str:
    r = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, encoding="utf-8",
                       errors="replace")
    if check and r.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)}: {r.stderr.strip()}")
    return r.stdout.strip()


def _drop_worktrees_on(repo: Path, branch: str, owned_dir: Path) -> list[str]:
    """Remove worktrees that have FORGE mission `branch` checked out AND live inside FORGE's own worktree folder
    (`owned_dir`). A worktree anywhere else (a human's, another tool's) is never touched; it is returned instead so
    the caller can report the branch as busy."""
    cur: str | None = None
    owned = owned_dir.resolve()
    foreign: list[str] = []
    for line in _git(repo, "worktree", "list", "--porcelain", check=False).splitlines():
        if line.startswith("worktree "):
            cur = line[len("worktree "):]
        elif line == f"branch refs/heads/{branch}" and cur and Path(cur).resolve() != repo.resolve():
            if Path(cur).resolve().is_relative_to(owned):
                _git(repo, "worktree", "remove", "--force", cur, check=False)
            else:
                foreign.append(cur)
    _git(repo, "worktree", "prune", check=False)
    return foreign


def run_mission(repo: str | Path, home: ProjectHome, mission: Mission, runtime: AgentRuntime,
                keep_worktree: bool = False, verify_command: list[str] | None = None,
                verify_timeout_s: int = 900, base: str | None = None,
                verify: Callable[[Path], dict] | None = None) -> MissionReport:
    """`verify_command` / `verify`: FORGE (not the agent) runs it on the result afterwards; its output is the
    evidence. `verify(worktree)` returns {passed, failed, errors, exit_code, timed_out, ...} (e.g. a container run).
    `base`: commit/branch the mission starts from (default: repo HEAD)."""
    repo = Path(repo).resolve()
    base = _git(repo, "rev-parse", base or "HEAD")
    branch = f"forge/{mission.work_item}/{mission.id}"
    wt = home.worktrees / f"{mission.id}-{int(time.time())}"
    log_dir = home.runs / "missions" / mission.id
    actor = f"agent:{runtime.caps.name}:{mission.id}"
    with Ledger(home.ledger_path) as led:
        led.append("mission.started", actor, mission.work_item,
                   {"mission": mission.id, "role": mission.role, "runtime": runtime.caps.name,
                    "model_family": runtime.caps.model_family, "base": base, "branch": branch,
                    "allowed_paths": mission.allowed_paths, "budget": mission.budget.__dict__})
        _git(repo, "worktree", "prune", check=False)
        busy = _drop_worktrees_on(repo, branch, home.worktrees)  # a crashed attempt's worktree still holds the branch
        if busy:
            raise RuntimeError(f"branch {branch} is checked out outside FORGE's worktrees ({busy}); not touching it")
        _git(repo, "branch", "-D", branch, check=False)          # a crashed earlier attempt may have left this branch
        _git(repo, "worktree", "add", "-b", branch, str(wt), base)
        report = MissionReport(mission, MissionResult("error"), branch=branch, base_commit=base)
        try:
            report.result = runtime.run(mission, wt, log_dir)
            led.append("mission.finished", actor, mission.work_item,
                       {"mission": mission.id, "status": report.result.status, "cost_usd": report.result.cost_usd,
                        "turns": report.result.turns, "duration_s": round(report.result.duration_s, 1),
                        "error": report.result.error[:300]})
            changes = changes_from_git(wt, base)          # working tree vs base, incl. untracked files
            report.changed_files = sorted(c.path for c in changes)
            report.audit = audit(changes, allowed_paths=mission.allowed_paths or None,
                                 test_literals=repo_test_literals(repo))
            led.append("evidence.diff_audit", "runner:diff_audit", mission.work_item,
                       {"mission": mission.id, "voided": report.audit.voided, "needs_review": report.audit.needs_review,
                        "blocking": sum(1 for f in report.audit.findings if f.severity == "block"),
                        "rules": sorted(report.audit.rules()), "files": report.changed_files})
            if verify and not report.audit.voided:
                report.tests = verify(wt)
                led.append("evidence.tests", "runner:forge-tests", mission.work_item,
                           {"mission": mission.id, **{k: v for k, v in report.tests.items() if k != "tail"}})
            elif verify_command and not report.audit.voided:
                t = run_tree(verify_command, cwd=wt, timeout_s=verify_timeout_s)
                counts = parse_pytest((t.stdout or "") + "\n" + (t.stderr or ""))
                report.tests = {**counts, "exit_code": t.returncode, "timed_out": t.timed_out}
                led.append("evidence.tests", "runner:forge-tests", mission.work_item,
                           {"mission": mission.id, "command": " ".join(verify_command), **report.tests})
            if report.accepted:
                _git(wt, "add", "-A")
                _git(wt, "-c", "user.name=FORGE", "-c", "user.email=forge@localhost", "commit", "-q", "-m",
                     f"{mission.work_item}: {mission.role} mission {mission.id}\n\nForge-Mission: {mission.id}\n"
                     f"Forge-Runtime: {runtime.caps.name} ({runtime.caps.model_family})\nForge-Audit: clean"
                     + (" (needs independent review)" if report.audit.needs_review else ""))
                report.mission_commit = _git(wt, "rev-parse", "HEAD")
                led.append("mission.committed", "system:forge", mission.work_item,
                           {"mission": mission.id, "commit": report.mission_commit, "branch": branch})
        finally:
            if not keep_worktree:
                _git(repo, "worktree", "remove", "--force", str(wt), check=False)
                _git(repo, "worktree", "prune", check=False)
            if report.mission_commit is None:   # nothing accepted: do not leave a dangling branch around
                _git(repo, "branch", "-D", branch, check=False)
    return report
