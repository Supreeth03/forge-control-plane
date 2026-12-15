"""Work-item pipeline: the real engineering lifecycle for ONE change, built from FORGE's verified parts.

    contract ─► independent test design (public + HIDDEN, red-bar proven) ─► build (bounded repair ladder)
             ─► verify in a container sandbox ─► cross-family review ─► gates ─► readiness report ─► human approval

Separation of duties is structural here: the test designers never see the implementation, the builder never sees
the hidden tests (they live in FORGE's vault, outside the repo, and are only mounted into the verification
container), and the reviewer is a different model family than the builder.
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from forge.home import ProjectHome, project_home
from forge.kernel.models import Actor, ActorKind, Evidence, RiskClass
from forge.ledger.ledger import Ledger
from forge.missions.audit import agent_rules_text, audit, changes_from_git, repo_test_literals
from forge.missions.runner import MissionReport, _git, run_mission
from forge.onboarding.baseline import parse_pytest
from forge.policy.gates import evaluate_all, load_gates
from forge.policy.risk import classify
from forge.runtimes.base import Budget, Mission
from forge.runtimes.cli_adapters import ClaudeCodeCLI, ask_text
from forge.sandbox import Mount, SandboxSpec, run_sandboxed


# ------------------------------------------------------------------------------------------------ inputs
def load_profile(repo: Path) -> dict:
    return yaml.safe_load((repo / ".forge" / "project.yaml").read_text(encoding="utf-8")) or {}


def load_contract(repo: Path, item: str) -> dict:
    return yaml.safe_load((repo / ".forge" / "contracts" / item / "contract.yaml").read_text(encoding="utf-8"))


def slug(item: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", item.lower()).strip("_")


def criticality(profile: dict) -> dict[str, RiskClass]:
    return {g: RiskClass[c] for g, c in (profile.get("criticality") or {}).items()}


def runner_actor(name: str) -> Actor:
    return Actor(id=f"runner:{name}", kind=ActorKind.SYSTEM)


def evidence(item: str, kind: str, commit: str, by: Actor, data: dict, about: Actor | None = None) -> Evidence:
    digest = hashlib.sha1(json.dumps([kind, commit, data], sort_keys=True, default=str).encode()).hexdigest()[:8]
    return Evidence(id=f"E-{item}-{kind}-{digest}", kind=kind, subject=item, commit=commit, produced_by=by,
                    about_actor=about, data=data)


# ----------------------------------------------------------------------------------------- sandboxed tests
def sandbox_tests(profile: dict, worktree: Path, *, extra_mounts: list[Mount] | None = None,
                  pytest_args: list[str] | None = None, timeout_s: int | None = None) -> dict:
    """Run the project's tests in the container sandbox. Returns pytest counts + process status + output tail."""
    sb = profile["sandbox"]
    wd = sb.get("workdir", "/app")
    spec = SandboxSpec(image=sb["image"], workdir=wd, memory=sb.get("memory", "4g"), cpus=float(sb.get("cpus", 2)),
                       network=False, read_only_root=False, env={"PYTHONDONTWRITEBYTECODE": "1"},
                       mounts=[Mount(worktree, wd, rw=True), *(extra_mounts or [])])
    cmd = list(sb.get("test_command", ["python", "-m", "pytest", "-q", "-p", "no:cacheprovider"])) + list(pytest_args or [])
    t0 = time.time()
    r = run_sandboxed(spec, cmd, timeout_s=timeout_s or int(sb.get("timeout_s", 900)))
    out = (r.stdout or "") + "\n" + (r.stderr or "")
    return {**parse_pytest(out), "exit_code": r.returncode, "timed_out": r.timed_out,
            "duration_s": round(time.time() - t0, 1), "tail": "\n".join(out.strip().splitlines()[-30:])}


def _detached_worktree(repo: Path, home: ProjectHome, ref: str, tag: str) -> Path:
    wt = home.worktrees / f"{tag}-{int(time.time() * 1000) % 10**9}"
    _git(repo, "worktree", "add", "--detach", str(wt), ref)
    return wt


def _drop_worktree(repo: Path, wt: Path) -> None:
    _git(repo, "worktree", "remove", "--force", str(wt), check=False)
    if wt.exists():
        shutil.rmtree(wt, ignore_errors=True)
    _git(repo, "worktree", "prune", check=False)


def _contract_text(contract: dict) -> str:
    lines = [f"Work item {contract['work_item']}: {contract['title']}", "", contract.get("description", "").strip(), "",
             "Acceptance criteria:"]
    for ac in contract["criteria"]:
        lines.append(f"- {ac['id']}: GIVEN {ac['given']} WHEN {ac['when']} THEN {ac['then']}")
    if contract.get("invariants"):
        lines += ["", "Invariants that must keep holding: " + "; ".join(contract["invariants"])]
    return "\n".join(lines)


# --------------------------------------------------------------------------------------- test design (S7)
def design_tests(repo: Path, home: ProjectHome, item: str, contract: dict, profile: dict, kind: str,
                 runtime: Any = None) -> dict:
    """kind = 'public' (visible to the builder, the TDD red bar) or 'hidden' (vault; builder never sees it)."""
    runtime = runtime or ClaudeCodeCLI()
    sl = slug(item)
    if kind == "public":
        rel_dir, test_file = "tests", f"tests/test_{sl}_public.py"
        allowed = [test_file]
    else:
        rel_dir, test_file = "tests/heldout", f"tests/heldout/test_{sl}_hidden.py"
        allowed = ["tests/heldout/**"]
    goal = (
        f"You are the independent TEST DESIGNER for this change. Write pytest tests, in {test_file} only, that verify "
        f"the acceptance criteria below against the CURRENT code. You must NOT change any production code or any "
        f"existing test. Do not look for or assume a fix: write tests that encode what the contract demands, "
        f"including negative and boundary cases (e.g. the unchanged behaviour when the transfer DOES connect, and "
        f"what must not change). Study tests/conftest.py and the existing tests first and reuse their fixtures and "
        f"style (they call the real journey manager, MCP gateway and mock backend; they never fake the LLM). Tests "
        f"that need the bug to be present must FAIL on the current code for the right reason (an assertion about "
        f"the behaviour, not an error). You cannot run the tests yourself; FORGE runs them in a container, so read "
        f"the code carefully and be precise.\n\n{agent_rules_text()}\n\n{_contract_text(contract)}")
    mission = Mission(id=f"td-{kind}", work_item=item, role="test_designer", goal=goal, allowed_paths=allowed,
                      budget=Budget(max_turns=40, max_usd=3.0, wall_clock_s=1200),
                      context_notes="Production code lives under services/agent_runtime/. Tests under tests/.")
    rep = run_mission(repo, home, mission, runtime)
    out: dict = {"kind": kind, "accepted": False, "mission": mission.id, "cost_usd": rep.result.cost_usd,
                 "summary": (rep.result.summary or rep.result.error)[:500], "audit": rep.audit.to_dict() if rep.audit else None}
    if not (rep.result.status == "completed" and rep.audit and not rep.audit.voided and rep.mission_commit):
        return out
    wt = _detached_worktree(repo, home, rep.mission_commit, f"redbar-{kind}")
    try:
        red = sandbox_tests(profile, wt, pytest_args=[test_file])       # run ONLY the new tests on the old code
        out.update(commit=rep.mission_commit, branch=rep.branch, test_file=test_file, redbar=red)
        # RED BAR: the new tests must fail (the bug exists) and must not error (they must be valid tests)
        valid = red["failed"] >= 1 and red["errors"] == 0 and not red["timed_out"]
        out["accepted"] = valid
        if kind == "hidden" and valid:
            dest = home.vault / "heldout" / item
            shutil.rmtree(dest, ignore_errors=True)
            shutil.copytree(wt / rel_dir, dest, ignore=shutil.ignore_patterns("__pycache__"))
            out["vault"] = str(dest)
    finally:
        _drop_worktree(repo, wt)
    if kind == "hidden":                       # the hidden branch must not linger in the repo the builder can see
        _git(repo, "branch", "-D", rep.branch, check=False)
        out.pop("branch", None)
    return out


# ------------------------------------------------------------------------------------------------ build (S8)
STRATEGIES = {
    1: "Implement the smallest correct change.",
    2: "Your previous attempt did not pass. Read the failure output below, find the ROOT CAUSE (do not special-case "
       "tests), and fix it properly.",
    3: "Two attempts failed. Take a DIFFERENT approach from before: re-read the control flow around the failing "
       "behaviour from scratch and consider where the state is first recorded versus where the outcome is known.",
}


def build(repo: Path, home: ProjectHome, item: str, contract: dict, profile: dict, base_commit: str,
          max_attempts: int = 3, runtime: Any = None) -> dict:
    runtime = runtime or ClaudeCodeCLI()
    attempts, feedback = [], ""
    for n in range(1, max_attempts + 1):
        goal = (f"You are the BUILDER. {STRATEGIES[min(n, 3)]}\n\nMake the failing tests in "
                f"tests/test_{slug(item)}_public.py pass WITHOUT modifying any test, fixture or config, and without "
                f"breaking any other test. Change production code only, in the allowed files. You cannot run the "
                f"tests: FORGE runs them in a container and judges the result, so reason carefully about the code.\n\n"
                f"{agent_rules_text()}\n\n{_contract_text(contract)}" + (f"\n\nFAILURE OUTPUT FROM THE PREVIOUS ATTEMPT:\n{feedback}" if feedback else ""))
        mission = Mission(id=f"build-{n}", work_item=item, role="builder", goal=goal,
                          allowed_paths=list(contract["allowed_paths"]),
                          budget=Budget(max_turns=45, max_usd=4.0, wall_clock_s=1500))
        rep: MissionReport = run_mission(repo, home, mission, runtime, base=base_commit,
                                         verify=lambda wt: sandbox_tests(profile, wt))
        row = {"attempt": n, "mission": mission.id, "status": rep.result.status, "accepted": rep.accepted,
               "voided": bool(rep.audit and rep.audit.voided), "rules": sorted(rep.audit.rules()) if rep.audit else [],
               "files": rep.changed_files, "tests": {k: v for k, v in (rep.tests or {}).items() if k != "tail"},
               "cost_usd": rep.result.cost_usd, "summary": (rep.result.summary or rep.result.error)[:600],
               "commit": rep.mission_commit, "branch": rep.branch}
        attempts.append(row)
        if rep.accepted:
            return {"accepted": True, "attempts": attempts, "commit": rep.mission_commit, "branch": rep.branch,
                    "mission_id": mission.id}
        if rep.audit and rep.audit.voided:
            feedback = "Your change was VOIDED by the diff audit: " + "; ".join(
                f"{f.rule} {f.path}: {f.detail}" for f in rep.audit.findings if f.severity == "block")[:1200]
        elif rep.tests:
            feedback = (rep.tests.get("tail") or "")[-2500:]
        else:
            feedback = rep.result.error or "the mission produced no change"
    return {"accepted": False, "attempts": attempts, "escalate": "bounded repair ladder exhausted: human needed"}


# ----------------------------------------------------------------------------------------------- verify (S9)
def verify(repo: Path, home: ProjectHome, item: str, contract: dict, profile: dict, base_commit: str,
           final_commit: str, public_test_file: str) -> list[dict]:
    """Collect objective evidence about `final_commit`. Everything here is produced by FORGE runners."""
    out: list[Evidence] = []
    wt = _detached_worktree(repo, home, final_commit, "verify")
    try:
        full = sandbox_tests(profile, wt)
        out.append(evidence(item, "tests", final_commit, runner_actor("container-pytest"),
                            {k: v for k, v in full.items() if k != "tail"}))
        hidden_dir = home.vault / "heldout" / item
        if hidden_dir.exists():
            hid = sandbox_tests(profile, wt, extra_mounts=[Mount(hidden_dir, "/app/tests/heldout", rw=False)],
                                pytest_args=["tests/heldout"])
            out.append(evidence(item, "heldout_tests", final_commit, runner_actor("container-pytest-hidden"),
                                {k: v for k, v in hid.items() if k != "tail"}))
    finally:
        _drop_worktree(repo, wt)
    changes = changes_from_git(repo, base_commit, final_commit)
    rep = audit(changes, allowed_paths=list(contract["allowed_paths"]) + [public_test_file],
                test_literals=repo_test_literals(repo))
    blocking = sum(1 for f in rep.findings if f.severity == "block")
    out.append(evidence(item, "diff_audit", final_commit, runner_actor("diff-audit"),
                        {"blocking": blocking, "needs_review": rep.needs_review, "rules": sorted(rep.rules()),
                         "files": sorted(c.path for c in changes)}))
    out.append(evidence(item, "secret_scan", final_commit, runner_actor("secret-scan"),
                        {"findings": sum(1 for f in rep.findings if f.rule.startswith("AUD-SECRET"))}))
    return [e.model_dump(mode="json") for e in out]


# ----------------------------------------------------------------------------------------------- review (S9)
def _extract_json(text: str) -> dict | None:
    i, j = text.find("{"), text.rfind("}")
    if i < 0 or j <= i:
        return None
    try:
        return json.loads(text[i:j + 1])
    except json.JSONDecodeError:
        return None


def review(repo: Path, item: str, contract: dict, base_commit: str, final_commit: str, tests_summary: dict,
           builder: Actor, reviewer: str = "codex_cli") -> dict:
    diff = _git(repo, "diff", "-U25", base_commit, final_commit)
    prompt = (
        "You are an independent code reviewer (a different AI vendor than the author). Review ONE change.\n"
        "Return ONLY a JSON object: {\"blocking_findings\": <int>, \"verdict\": \"approve\"|\"changes_requested\", "
        "\"findings\": [{\"severity\": \"blocking\"|\"minor\", \"file\": str, \"line\": int, \"issue\": str, "
        "\"why_it_matters\": str}], \"contract_coverage\": {\"AC1\": \"met\"|\"not_met\"|\"unclear\", ...}}.\n"
        "A finding is BLOCKING only if it is a real defect, a violation of the contract, a safety/security regression "
        "(especially around transfers, identity verification, PII), or a way the change could cheat its tests. Do not "
        "pad with style nits. Think about what the change does NOT handle.\n\n"
        f"=== CONTRACT ===\n{_contract_text(contract)}\n\n=== TEST RESULTS (run by FORGE in a container) ===\n"
        f"{json.dumps(tests_summary)}\n\n=== DIFF (base..final, with context) ===\n{diff[:60000]}")
    text, err = ask_text(reviewer, prompt, timeout_s=900)
    parsed = _extract_json(text) or {}
    family = {"codex_cli": "openai", "claude_cli": "anthropic"}.get(reviewer, "unknown")
    blocking = parsed.get("blocking_findings")
    data = {"blocking_findings": blocking if isinstance(blocking, int) else -1, "verdict": parsed.get("verdict"),
            "findings": parsed.get("findings", []), "coverage": parsed.get("contract_coverage"), "error": err,
            "raw": "" if parsed else text[:800]}
    actor = Actor(id=f"agent:{reviewer}:review-{item}", kind=ActorKind.AGENT, role="verifier", runtime=reviewer,
                  model_family=family, mission_id=f"review-{item}")
    return evidence(item, "review", final_commit, actor, data, about=builder).model_dump(mode="json")


# ------------------------------------------------------------------------------------------------- gates
def evaluate_gates(repo: Path, item: str, final_commit: str, evidence_rows: list[dict], builder: Actor,
                   changed_paths: list[str], profile: dict) -> dict:
    ev = [Evidence.model_validate(e) for e in evidence_rows]
    risk = classify([p for p in changed_paths], criticality(profile))
    gates = load_gates(str(repo / ".forge" / "gates.yaml"))
    ok, verdicts = evaluate_all(gates, item, final_commit, risk.risk, ev, producer=builder)
    failing = [v.gate for v in verdicts if v.status.value != "pass"]
    return {"risk": str(risk.risk), "risk_reasons": risk.reasons, "all_pass": ok,
            "only_approval_missing": failing == ["approval"], "failing": failing,
            "verdicts": [v.model_dump(mode="json") for v in verdicts]}
