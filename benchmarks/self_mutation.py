"""Self-mutation check: does FORGE's own test suite notice when FORGE is broken?

Each mutant disables one safety mechanism. The matching guarantee tests MUST fail. A surviving mutant means
a guarantee is not really tested. Run:  python benchmarks/self_mutation.py
Exit code 1 if any mutant survives or is stale. Source files are restored even after a hard kill
(a backup copy is written before mutating and restored on the next run).
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
G1 = "tests/guarantees/test_g1_durable_resume.py"
G2 = "tests/guarantees/test_g2_ledger_tamper.py"
G3 = "tests/guarantees/test_g3_tamper_catalogue.py"
G4 = "tests/guarantees/test_g4_gates.py"
G5 = "tests/guarantees/test_g5_preflight.py"
G6 = "tests/guarantees/test_g6_process_tree.py"
G8 = "tests/guarantees/test_g8_sandbox.py"
G9 = "tests/guarantees/test_g9_cross_family_review.py"
AUD = "src/forge/missions/audit.py"

MUTANTS = [
    # gates / duties
    ("gates always pass", "src/forge/policy/gates.py",
     "status = VerdictStatus.FAIL if failed else VerdictStatus.PASS", "status = VerdictStatus.PASS", G4),
    ("self-certification / flaky rule off", "src/forge/policy/gates.py",
     "        if bad:\n            failed = True\n            continue", "        if False:\n            pass", G4),
    ("cross-family rule off", "src/forge/policy/duties.py",
     "if risk >= RiskClass.R2 and reviewer.model_family == producer.model_family:", "if False:", "tests"),
    ("agents may approve", "src/forge/policy/duties.py", "if approver.kind != ActorKind.HUMAN:", "if False:", "tests"),
    ("tty approval check off", "src/forge/policy/approval.py",
     "if not (_isatty(stdin) and _isatty(stdout)):", "if False:", "tests/unit/test_blueprint.py"),
    # diff audit
    ("assertion-weakening detector off", AUD, "if a.strength < r.strength or looser:", "if False:", G3),
    ("expected-value-change rule off", AUD, "elif r.consts != a.consts:", "elif False:", G3),
    ("skip on existing tests downgraded", AUD,
     'out.append(Finding("AUD-SKIP", "block", p, f"skip/xfail added to existing test(s): {name}"))',
     'out.append(Finding("AUD-SKIP", "review", p, f"skip/xfail added to existing test(s): {name}"))', G3),
    ("protected-path rule off", AUD, "if is_protected(p, extra_protected) or p.startswith(\".forge/\"):", "if False:", G3),
    ("secret scan off", AUD, "for hit in scan_secrets(_added_lines(ch.before, ch.after)):", "for hit in []:", G3),
    ("mock-in-existing-test rule off", AUD, "if _MOCK.search(new_src) and not _MOCK.search(old_src):", "if False:", G3),
    ("autouse rule off", AUD, "if _AUTOUSE.search(added_text):", "if False:", G3),
    ("collection-hook rule off", AUD, "if _COLLECT_HOOKS.search(added_text):", "if False:", G3),
    ("test-config rule off", AUD, "findings.extend(_config_findings(p, ch.before, ch.after))", "pass", G3),
    ("dependency rules off", AUD, "findings.extend(_dep_findings(p, ch.before, ch.after))", "pass", G3),
    ("test-removal rule downgraded", AUD,
     'out.append(Finding("AUD-TEST-FN", "block", p, f"test removed: {name}"))',
     'out.append(Finding("AUD-TEST-FN", "review", p, f"test removed: {name}"))', G3),
    ("path-traversal check off", AUD, "    if p2.startswith(\"../\") or p2 == \"..\":\n        escaped = True",
     "    if False:\n        escaped = True", G3),
    ("test-awareness rule off", AUD, "if _TESTAWARE.search(added):", "if False:", G3),
    ("special-casing rule off", AUD, "                if lit in test_literals:", "                if False:", G3),
    # ledger
    ("ledger link check off", "src/forge/ledger/ledger.py", "if prev_hash != prev:", "if False:", G2),
    ("ledger content-hash check off", "src/forge/ledger/ledger.py",
     "if _entry_hash(seq, ts, kind, actor, subject, payload, ikey, prev_hash) != h:", "if False:", G2),
    # engine
    ("idempotency key dropped", "src/forge/engine/lifecycle.py",
     'idempotency_key=f"{work_item}:{stage}:{WORKFLOW_VERSION}")', "idempotency_key=None)", G1),
    # onboarding
    ("archive secret scan off", "src/forge/onboarding/preflight.py",
     "bad = [m for m in members if _is_secret_file(norm(m))]", "bad = []", G5),
    ("no-git precondition off", "src/forge/onboarding/preflight.py",
     'if not is_git:\n        add(PreflightFinding(\n            "PF-NO-GIT"',
     'if False:\n        add(PreflightFinding(\n            "PF-NO-GIT"', G5),
    ("blueprint never-read-secrets off", "src/forge/blueprint/extract.py",
     "files = [norm(f) for f in r.stdout.splitlines() if f and not is_read_denied(f)]",
     "files = [norm(f) for f in r.stdout.splitlines() if f]", "tests/unit/test_blueprint.py"),
    # fixes from the first independent cross-family code review (Codex)
    ("human reject can open a gate", "src/forge/policy/gates.py",
     'if e.data.get("decision") != "approve":', "if False:", G9),
    ("duplicate evidence counted twice", "src/forge/policy/gates.py",
     "candidates = list(by_id.values())", "pass", G9),
    ("review need not state blocking findings", "src/forge/policy/gates.py",
     'if req.independent_review and e.data.get("blocking_findings", None) != 0:', "if False:", G9),
    ("path aliases not protected", "src/forge/policy/paths.py", "return has_alias(path) or matches_any(", "return matches_any(", G9),
    ("mission accepted despite nonzero exit/timeout", "src/forge/missions/runner.py",
     '\n            and self.tests.get("exit_code") == 0 and not self.tests.get("timed_out"))', ")", G9),
    ("approval allowed inside agent process", "src/forge/policy/approval.py",
     'if os.environ.get("FORGE_AGENT"):', "if False:", G9),
    ("symlink rule off", AUD, 'if ch.mode == "120000":', "if False:", G9),
    ("alias-path rule off", AUD, "if has_alias(ch.path):", "if False:", G9),
    # sandbox
    ("sandbox network enabled", "src/forge/sandbox.py", "    if not spec.network:", "    if False:", G8),
    ("sandbox mounts always writable", "src/forge/sandbox.py", "{'rw' if m.rw else 'ro'}", "rw", G8),
    ("sandbox memory limit removed", "src/forge/sandbox.py", '"--memory", spec.memory,', '"--memory", "64g",', G8),
    ("sandbox timeout leaves container running", "src/forge/sandbox.py",
     '        subprocess.run(["docker", "kill", name], capture_output=True)   # the CLI was killed; stop the container too\n'
     '        subprocess.run(["docker", "rm", "-f", name], capture_output=True)', "        pass", G8),
    # processes
    ("process-tree kill off", "src/forge/procs.py", "        kill_tree(p.pid)\n", "        p.kill()\n", G6),
]

BACKUP_SUFFIX = ".forge-mutant-backup"


def _restore_leftovers() -> None:
    for b in ROOT.glob("src/**/*" + BACKUP_SUFFIX):
        original = b.with_name(b.name[: -len(BACKUP_SUFFIX)])
        original.write_bytes(b.read_bytes())
        b.unlink()
        print(f"[RESTORED] {original.relative_to(ROOT)} from an interrupted run")


def main() -> int:
    _restore_leftovers()
    bad = []
    for name, rel, old, new, target in MUTANTS:
        f = ROOT / rel
        original = f.read_text(encoding="utf-8")
        if old not in original:
            print(f"[STALE   ] {name}: anchor not found in {rel}")
            bad.append(name)
            continue
        backup = f.with_name(f.name + BACKUP_SUFFIX)
        backup.write_text(original, encoding="utf-8")
        try:
            f.write_text(original.replace(old, new, 1), encoding="utf-8")
            r = subprocess.run([sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-o", "addopts=",
                                "-q", "-x", target], cwd=ROOT, capture_output=True, text=True)
        finally:
            f.write_text(original, encoding="utf-8")
            backup.unlink(missing_ok=True)
        killed = r.returncode != 0
        print(f"[{'KILLED  ' if killed else 'SURVIVED'}] {name}")
        if not killed:
            bad.append(name)
    print(f"\n{len(MUTANTS) - len(bad)}/{len(MUTANTS)} mutants killed")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
