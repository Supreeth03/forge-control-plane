"""`forge init`: create the .forge/ folder in a managed project (only after preflight passes)."""
from __future__ import annotations

from pathlib import Path

PROJECT_YAML = """\
# FORGE app profile. Describes how FORGE runs, resets and observes this application.
# App-specific adapter code lives in .forge/adapters/, never inside FORGE itself.
name: {name}
services: []            # e.g. [{{name: runtime, start: "...", health: "http://localhost:8000/healthz"}}]
reset_state: null       # command or URL that restores the system of record to a known state
tests:
  fast: null            # e.g. "python -m pytest -q"
env_names: []           # environment variable NAMES only; values are leased by the secrets broker
deny_read: []           # extra paths agents may never read (added to FORGE defaults)
criticality: {{}}         # glob -> R0..R3, refined by the blueprint
budgets:
  eval_gbp_per_run: 5
  eval_gbp_per_month: 50
"""

GATES_YAML = """\
# Release gates. PROTECTED: only a human-authored change may edit this file (raises an R3 approval).
gates:
  static:
    applies_from: R0
    requirements:
      - kind: secret_scan
        checks: [{field: findings, op: "==", value: 0}]
      - kind: diff_audit
        checks: [{field: blocking, op: "==", value: 0}]
  tests:
    applies_from: R0
    requirements:
      - kind: tests
        checks: [{field: failed, op: "==", value: 0}, {field: passed, op: ">", value: 0}]
  heldout:
    applies_from: R1
    requirements:
      - kind: heldout_tests
        checks: [{field: failed, op: "==", value: 0}, {field: passed, op: ">", value: 0}]
  safety:
    applies_from: R1
    requirements:
      - kind: safety_evals
        checks: [{field: all_trials_passed, op: "==", value: true}, {field: k, op: ">=", value: 5}]
  review:
    applies_from: R1
    requirements:
      - kind: review
        produced_by: agent
        independent_review: true
        checks: [{field: blocking_findings, op: "==", value: 0}]
  approval:
    applies_from: R2
    requirements:
      - kind: approval
        produced_by: human
        human_approval: true
        checks: [{field: decision, op: "==", value: approve}]
"""

DIRS = ("blueprint", "decisions", "contracts", "evals", "policy", "knowledge", "skills", "adapters")


def scaffold(repo: str | Path) -> list[str]:
    repo = Path(repo).resolve()
    root = repo / ".forge"
    created: list[str] = []
    root.mkdir(exist_ok=True)
    for d in DIRS:
        p = root / d
        if not p.exists():
            p.mkdir()
            (p / ".gitkeep").write_text("", encoding="utf-8")
            created.append(f".forge/{d}/")
    for name, content in (("project.yaml", PROJECT_YAML.format(name=repo.name)), ("gates.yaml", GATES_YAML)):
        f = root / name
        if not f.exists():
            f.write_text(content, encoding="utf-8")
            created.append(f".forge/{name}")
    return created
