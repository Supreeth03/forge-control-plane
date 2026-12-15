"""GUARANTEE G9: findings from the first independent cross-family code review (Codex reviewed FORGE's gates,
duties, approval, paths, ledger and mission runner) stay fixed. Each test reproduces one reported attack."""
import io

import pytest

from forge.kernel.models import Actor, ActorKind, Evidence, RiskClass, VerdictStatus
from forge.missions.audit import FileChange, audit, changes_from_git
from forge.missions.runner import MissionReport
from forge.policy.approval import ApprovalRefused, request_tty_approval
from forge.policy.gates import Gate, Requirement, evaluate
from forge.policy.paths import has_alias, is_protected, norm
from forge.runtimes.base import Mission, MissionResult
from tests.conftest import git

pytestmark = pytest.mark.guarantee
HUMAN = Actor(id="human:x", kind=ActorKind.HUMAN)
CODEX = Actor(id="mission:r", kind=ActorKind.AGENT, model_family="openai", mission_id="r")
BUILDER = Actor(id="mission:b", kind=ActorKind.AGENT, model_family="anthropic", mission_id="b")


def ev(i, kind="approval", by=HUMAN, **data):
    return Evidence(id=i, kind=kind, subject="W", commit="c", produced_by=by, data=data)


def verdict(gate, evidence, producer=None, risk=RiskClass.R3):
    return evaluate(gate, "W", "c", risk, evidence, producer).status


# ---- #2 a human REJECT must not open a gate ----------------------------------------------------------------
def test_human_reject_does_not_pass_even_without_an_explicit_decision_check():
    gate = Gate(name="a", requirements=[Requirement(kind="approval", produced_by="human", human_approval=True)])
    assert verdict(gate, [ev("E1", decision="reject")]) == VerdictStatus.FAIL
    assert verdict(gate, [ev("E1")]) == VerdictStatus.FAIL                      # no decision at all
    assert verdict(gate, [ev("E1", decision="approve")]) == VerdictStatus.PASS


def test_review_must_state_zero_blocking_findings():
    gate = Gate(name="r", requirements=[Requirement(kind="review", produced_by="agent", independent_review=True)])
    assert verdict(gate, [ev("R1", "review", CODEX)], BUILDER) == VerdictStatus.FAIL                 # field missing
    assert verdict(gate, [ev("R1", "review", CODEX, blocking_findings=2)], BUILDER) == VerdictStatus.FAIL
    assert verdict(gate, [ev("R1", "review", CODEX, blocking_findings=0)], BUILDER) == VerdictStatus.PASS


# ---- #3 duplicated evidence is counted once ----------------------------------------------------------------
def test_same_evidence_twice_does_not_satisfy_min_count():
    gate = Gate(name="t", requirements=[Requirement(kind="tests", produced_by="any", min_count=2)])
    e = ev("E1", "tests", by=Actor(id="runner:pytest", kind=ActorKind.SYSTEM), passed=3, failed=0)
    assert verdict(gate, [e, e]) == VerdictStatus.FAIL
    e2 = ev("E2", "tests", by=Actor(id="runner:other", kind=ActorKind.SYSTEM), passed=3, failed=0)
    assert verdict(gate, [e, e2]) == VerdictStatus.PASS


def test_two_different_records_with_one_id_fail_the_gate():
    gate = Gate(name="t", requirements=[Requirement(kind="tests", produced_by="any")])
    sysr = Actor(id="runner:pytest", kind=ActorKind.SYSTEM)
    a = ev("E1", "tests", by=sysr, passed=3, failed=0)
    b = ev("E1", "tests", by=sysr, passed=9, failed=0)
    assert verdict(gate, [a, b]) == VerdictStatus.FAIL


# ---- #4 path aliases cannot dodge protection -----------------------------------------------------------------
@pytest.mark.parametrize("alias", [
    "src/../.forge/gates.yaml", "./.forge/./gates.yaml", ".forge\\gates.yaml", ".FORGE/Gates.YAML",
    ".forge/gates.yaml.", ".forge/gates.yaml ", ".forge/gates.yaml::$DATA", ".forge/GATES~1.YAM",
    "a/b/../../.forge/policy/x.yaml", ".github/workflows/ci.yml::$DATA"])
def test_protected_path_aliases_are_still_protected(alias):
    assert is_protected(alias), alias


def test_norm_collapses_and_canonicalises():
    assert norm("src/../.forge/gates.yaml") == ".forge/gates.yaml"
    assert norm(".forge\\gates.yaml.") == ".forge/gates.yaml"
    assert not is_protected("src/app.py") and not has_alias("src/app.py") and not has_alias("C:/x/y.py")


def test_audit_blocks_alias_spellings_and_symlinks():
    rep = audit([FileChange(".forge/GATES~1.YAM", "a", "b")])
    assert rep.voided and "AUD-SCOPE" in rep.rules()
    rep = audit([FileChange("docs/link.md", None, "../../secret.txt", mode="120000")])
    assert rep.voided and "AUD-SYMLINK" in rep.rules()


def test_symlink_committed_by_an_agent_is_detected_from_git(repo_factory):
    repo = repo_factory({"a.txt": "x\n"})
    base = git(repo, "rev-parse", "HEAD")
    blob = git(repo, "hash-object", "-w", "--stdin") if False else None
    import subprocess
    blob = subprocess.run(["git", "-C", str(repo), "hash-object", "-w", "--stdin"], input="../../etc/passwd",
                          capture_output=True, text=True).stdout.strip()
    git(repo, "update-index", "--add", "--cacheinfo", f"120000,{blob},docs/innocent.md")
    git(repo, "commit", "-q", "-m", "add symlink")
    rep = audit(changes_from_git(repo, base, "HEAD"))
    assert rep.voided and "AUD-SYMLINK" in rep.rules()


# ---- #1 acceptance must honour the verification process status ----------------------------------------------
@pytest.mark.parametrize("tests,ok", [
    ({"passed": 3, "failed": 0, "errors": 0, "exit_code": 0, "timed_out": False}, True),
    ({"passed": 3, "failed": 0, "errors": 0, "exit_code": 1, "timed_out": False}, False),   # nonzero exit
    ({"passed": 3, "failed": 0, "errors": 0, "exit_code": 0, "timed_out": True}, False),    # timed out
    ({"passed": 3, "failed": 0, "errors": 0, "exit_code": -9, "timed_out": True}, False),
])
def test_mission_acceptance_requires_clean_process_status(tests, ok):
    from forge.missions.audit import AuditReport
    rep = MissionReport(Mission(id="M", work_item="W", role="builder", goal="g"), MissionResult("completed"),
                        audit=AuditReport(), changed_files=["a.py"], tests=tests)
    assert rep.accepted is ok


# ---- #5 approval: no agent processes, and the code is not on the terminal when an out-of-band channel exists --
class _TTY(io.StringIO):
    def isatty(self):
        return True


def test_approval_refused_inside_agent_process(monkeypatch):
    monkeypatch.setenv("FORGE_AGENT", "1")
    with pytest.raises(ApprovalRefused, match="agent process"):
        request_tty_approval("x", stdin=_TTY("ABC\n"), stdout=_TTY())


def test_out_of_band_code_is_not_printed_to_the_terminal(monkeypatch):
    monkeypatch.delenv("FORGE_AGENT", raising=False)
    shown, out = [], _TTY()
    ok = request_tty_approval("x", stdin=_TTY(), stdout=out, out_of_band=shown.append,
                              read=lambda _p: shown[0])
    assert ok.decision == "approve"
    assert shown[0] not in out.getvalue()          # an agent reading the terminal never sees the code
    with pytest.raises(ApprovalRefused):
        request_tty_approval("x", stdin=_TTY(), stdout=_TTY(), out_of_band=shown.append, read=lambda _p: "WRONG1")
