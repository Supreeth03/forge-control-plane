"""Run tests in the project's fixed container, and turn failures into REPRODUCTIONS that never leak exam code.

Hidden tests are written by Whim's test architect with (a) a docstring naming the brief clause and the behaviour, and
(b) an assertion message "CLAUSE <id>: expected <...>, got <...>". A failure is reported to the builder as
docstring + message only. Visible tests may be shown in full (the builder can read them anyway).
"""
from __future__ import annotations

import ast
import re
import shutil
import subprocess
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from forge.procs import run_tree

_SUMMARY = re.compile(r"(\d+) (passed|failed|errors?|skipped)")
_LINE = re.compile(r"^(FAILED|ERROR) (\S+?\.py)(?:::(\w+))?(?:\[[^\]]*\])?(?: - (.*))?$", re.M)


@dataclass
class TestRun:
    passed: int = 0
    failed: int = 0
    errors: int = 0
    timed_out: bool = False
    failures: list[dict] = field(default_factory=list)   # {file, test, message}
    output: str = ""

    @property
    def green(self) -> bool:
        return not self.timed_out and self.failed == 0 and self.errors == 0 and self.passed > 0


def pytest_in_container(tree: Path, image: str, targets: list[str], extra_mounts: dict[Path, str] | None = None,
                        timeout_s: int = 900) -> TestRun:
    name = f"whim-{uuid.uuid4().hex[:10]}"
    cmd = ["docker", "run", "--rm", "--name", name, "--network", "none", "--memory", "2g", "--cpus", "2",
           "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "-e", "PYTHONDONTWRITEBYTECODE=1",
           "-v", f"{tree.resolve()}:/app:rw"]
    for host, inside in (extra_mounts or {}).items():
        cmd += ["-v", f"{host.resolve()}:{inside}:ro"]
    cmd += ["-w", "/app", image, "python", "-m", "pytest", "-q", "-p", "no:cacheprovider", "-rfE", "--tb=short",
            *targets]
    r = run_tree(cmd, timeout_s=timeout_s)
    if r.timed_out:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True)
    out = (r.stdout or "") + "\n" + (r.stderr or "")
    run = TestRun(timed_out=r.timed_out, output=out[-20000:])
    for line in reversed(out.strip().splitlines()[-25:]):
        found = _SUMMARY.findall(line)
        if found:
            for n, k in found:
                setattr(run, "errors" if k.startswith("error") else k, int(n))
            break
    seen = set()
    for kind, f, t, msg in _LINE.findall(out):
        key = (f, t)
        if key in seen:
            continue
        seen.add(key)
        run.failures.append({"kind": kind, "file": f, "test": t, "message": _clean(msg or "")})
    return run


def _clean(msg: str) -> str:
    """Keep the test author's message, drop pytest's re-printed assert expression (it can quote test code)."""
    msg = re.sub(r"^AssertionError:\s*", "", msg)
    return re.split(r"\s+assert\s", msg, maxsplit=1)[0].strip()[:400]


def docstrings(test_file: Path) -> dict[str, str]:
    try:
        tree = ast.parse(test_file.read_text(encoding="utf-8"))
    except (SyntaxError, OSError):
        return {}
    return {n.name: (ast.get_docstring(n) or "").strip() for n in tree.body
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name.startswith("test")}


def repro(failure: dict, vault_files: dict[str, Path]) -> str:
    """One failing hidden test -> what the builder may see: its behaviour + clause + expected/actual. No code."""
    doc = ""
    for rel, path in vault_files.items():
        if failure["file"].endswith(rel):
            doc = docstrings(path).get(failure["test"], "")
    return f"- {doc or '(behaviour not described)'}\n  observed: {failure['message'] or 'the check failed'}"


def remove_tests(path: Path, names: set[str]) -> list[str]:
    """Delete whole test functions (decorators included) by name; returns what was removed."""
    src = path.read_text(encoding="utf-8")
    lines = src.splitlines(keepends=True)
    spans = []
    for node in ast.parse(src).body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in names:
            start = min([d.lineno for d in node.decorator_list] + [node.lineno]) - 1
            spans.append((start, node.end_lineno, node.name))
    for start, end, _ in sorted(spans, reverse=True):
        del lines[start:end]
    path.write_text("".join(lines), encoding="utf-8")
    return [s[2] for s in spans]


def stage_tree(repo: Path, dest: Path) -> Path:
    """A throwaway copy of the repo's committed HEAD plus its working changes (so tests never touch the real repo)."""
    shutil.rmtree(dest, ignore_errors=True)
    shutil.copytree(repo, dest, ignore=shutil.ignore_patterns(".git", "__pycache__", ".pytest_cache"))
    return dest
