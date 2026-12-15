"""Baseline execution: run the project's own test command in a CLEAN checkout of HEAD.

Running from a fresh git worktree (not the developer's folder) proves the committed state reproduces:
nothing un-committed, ignored or local leaks into the result. The interpreter may come from the original
repo (e.g. `{repo}/.venv/...`) because virtualenvs are deliberately not committed.
"""
from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from forge.procs import run_tree

_PYTEST_SUMMARY = re.compile(r"(\d+)\s+(passed|failed|errors?|skipped|xfailed|xpassed|deselected|warnings?)")


@dataclass
class TestRun:
    command: str
    commit: str
    exit_code: int
    passed: int = 0
    failed: int = 0
    errors: int = 0
    skipped: int = 0
    duration_s: float = 0.0
    tail: str = ""
    timed_out: bool = False

    @property
    def ok(self) -> bool:
        return (not self.timed_out) and self.exit_code == 0 and self.failed == 0 and self.errors == 0 \
            and self.passed > 0

    def as_evidence_data(self) -> dict:
        return {"passed": self.passed, "failed": self.failed, "errors": self.errors, "skipped": self.skipped,
                "timed_out": self.timed_out,
                "exit_code": self.exit_code, "duration_s": round(self.duration_s, 2), "command": self.command}


def parse_pytest(output: str) -> dict[str, int]:
    counts = {"passed": 0, "failed": 0, "errors": 0, "skipped": 0}
    lines = [l for l in output.strip().splitlines() if l.strip()]
    for line in reversed(lines[-15:]):
        found = _PYTEST_SUMMARY.findall(line)
        if found and any(k in ("passed", "failed") or k.startswith("error") for _, k in found):
            for n, k in found:
                key = "errors" if k.startswith("error") else k
                if key in counts:
                    counts[key] = int(n)
            break
    return counts


def _git(repo: Path, *args: str) -> str:
    r = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)}: {r.stderr.strip()}")
    return r.stdout.strip()


def run_baseline(repo: str | Path, command: str, worktrees_dir: str | Path, timeout_s: int = 1800,
                 env_extra: dict[str, str] | None = None) -> TestRun:
    repo = Path(repo).resolve()
    commit = _git(repo, "rev-parse", "HEAD")
    wt = Path(worktrees_dir) / f"baseline-{commit[:10]}-{int(time.time())}"
    _git(repo, "worktree", "add", "--detach", str(wt), commit)
    try:
        cmd = command.replace("{repo}", str(repo)).replace("{worktree}", str(wt))
        env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", **(env_extra or {})}
        for k in [k for k in env if k.startswith(("AZURE_", "OPENAI_", "ANTHROPIC_"))]:
            env.pop(k)  # baseline tests must not silently use live credentials
        t0 = time.time()
        r = run_tree(shlex.split(cmd, posix=False), cwd=wt, timeout_s=timeout_s, env=env)
        out = (r.stdout or "") + "\n" + (r.stderr or "")
        counts = parse_pytest(out)
        return TestRun(cmd, commit, r.returncode, duration_s=time.time() - t0,
                       tail="\n".join(out.strip().splitlines()[-12:]), timed_out=r.timed_out, **counts)
    finally:
        subprocess.run(["git", "-C", str(repo), "worktree", "remove", "--force", str(wt)], capture_output=True)
        if wt.exists():
            shutil.rmtree(wt, ignore_errors=True)
        subprocess.run(["git", "-C", str(repo), "worktree", "prune"], capture_output=True)
