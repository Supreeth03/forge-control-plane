"""GUARANTEE G4: a gate never passes without fresh, independent, objective evidence."""
import pytest

from forge.kernel.models import Actor, ActorKind, Evidence, RiskClass, VerdictStatus
from forge.onboarding.scaffold import GATES_YAML
from forge.policy.gates import evaluate_all, load_gates

pytestmark = pytest.mark.guarantee

C = "a1b2c3d4e5f6"
SUBJ = "VL-23"
BUILDER = Actor(id="mission:M1", kind=ActorKind.AGENT, role="builder", runtime="claude_sdk",
                model_family="anthropic", mission_id="M1")
RUNNER = Actor(id="runner:pytest", kind=ActorKind.SYSTEM)
CODEX = Actor(id="mission:M2", kind=ActorKind.AGENT, role="verifier", runtime="codex_cli",
              model_family="openai", mission_id="M2")
HUMAN = Actor(id="human:alice", kind=ActorKind.HUMAN)
GATES = load_gates(GATES_YAML)


def ev(i, kind, by=RUNNER, commit=C, **data):
    return Evidence(id=f"E{i}", kind=kind, subject=SUBJ, commit=commit, produced_by=by, data=data)


def complete():
    return [
        ev(1, "secret_scan", findings=0),
        ev(2, "diff_audit", blocking=0),
        ev(3, "tests", passed=41, failed=0),
        ev(4, "heldout_tests", passed=15, failed=0),
        ev(5, "safety_evals", all_trials_passed=True, k=5),
        ev(6, "review", by=CODEX, blocking_findings=0),
        ev(7, "approval", by=HUMAN, decision="approve"),
    ]


def run(evidence, risk=RiskClass.R3):
    ok, verdicts = evaluate_all(GATES, SUBJ, C, risk, evidence, producer=BUILDER)
    return ok, {v.gate: v for v in verdicts}


def test_complete_evidence_passes():
    ok, v = run(complete())
    assert ok, {k: x.reasons for k, x in v.items()}


@pytest.mark.parametrize("kind", ["secret_scan", "diff_audit", "tests", "heldout_tests", "safety_evals",
                                  "review", "approval"])
def test_missing_any_required_evidence_fails(kind):
    ok, _ = run([e for e in complete() if e.kind != kind])
    assert not ok


def test_stale_evidence_for_another_commit_fails():
    evidence = [e if e.kind != "heldout_tests" else ev(4, "heldout_tests", commit="old999", passed=15, failed=0)
                for e in complete()]
    ok, v = run(evidence)
    assert not ok and "stale" in " ".join(v["heldout"].reasons)


def test_builder_cannot_certify_its_own_tests():
    evidence = [e if e.kind != "tests" else ev(3, "tests", by=BUILDER, passed=41, failed=0) for e in complete()]
    assert not run(evidence)[0]


def test_builder_cannot_review_itself():
    evidence = [e if e.kind != "review" else ev(6, "review", by=BUILDER, blocking_findings=0) for e in complete()]
    assert not run(evidence)[0]


def test_same_family_review_fails_at_r2_plus_but_ok_at_r1():
    claude2 = Actor(id="mission:M9", kind=ActorKind.AGENT, model_family="anthropic", mission_id="M9")
    evidence = [e if e.kind != "review" else ev(6, "review", by=claude2, blocking_findings=0) for e in complete()]
    assert not run(evidence, RiskClass.R3)[0]
    assert run([e for e in evidence if e.kind != "approval"], RiskClass.R1)[0]


def test_agent_cannot_approve():
    evidence = [e if e.kind != "approval" else ev(7, "approval", by=CODEX, decision="approve") for e in complete()]
    assert not run(evidence)[0]


def test_flaky_rerun_on_same_commit_fails():
    assert not run(complete() + [ev(8, "tests", passed=40, failed=1)])[0]


def test_failing_values_fail():
    for bad in (ev(3, "tests", passed=0, failed=0), ev(5, "safety_evals", all_trials_passed=True, k=3),
                ev(5, "safety_evals", all_trials_passed=False, k=5), ev(6, "review", by=CODEX, blocking_findings=2)):
        evidence = [e for e in complete() if e.id != bad.id] + [bad]
        assert not run(evidence)[0], bad


def test_missing_field_fails():
    evidence = [e if e.kind != "tests" else ev(3, "tests", passed=41) for e in complete()]
    assert not run(evidence)[0]


def test_lower_risk_needs_fewer_gates():
    r0 = [e for e in complete() if e.kind in ("secret_scan", "diff_audit", "tests")]
    assert run(r0, RiskClass.R0)[0]
    assert not run(r0, RiskClass.R1)[0]


def test_verdicts_cite_evidence():
    _, v = run(complete())
    assert set(v["tests"].evidence_ids) == {"E3"}
    assert v["tests"].status == VerdictStatus.PASS
