import pytest

from forge.kernel.models import Actor, ActorKind, RiskClass
from forge.policy.duties import IndependenceViolation, check_approver, check_review_independence
from forge.policy.paths import is_protected, is_read_denied, matches
from forge.policy.risk import classify


@pytest.mark.parametrize("path,pattern,expected", [
    ("services/agent_runtime/journeys/idv.py", "services/**", True),
    ("services\\agent_runtime\\journeys\\idv.py", "services/**/idv.py", True),
    ("a/b/c.py", "**/c.py", True),
    ("c.py", "**/c.py", True),
    ("a/b/c.py", "a/*.py", False),
    ("tests/test_x.py", "tests/*.py", True),
])
def test_glob(path, pattern, expected):
    assert matches(path, pattern) is expected


@pytest.mark.parametrize("path", [".forge/gates.yaml", ".forge/policy/x.yaml", ".github/workflows/ci.yml",
                                  ".forge/evals/s.yaml", ".FORGE/GATES.YAML"])
def test_protected(path):
    assert is_protected(path)


@pytest.mark.parametrize("path,denied", [(".env", True), ("backend/.env", True), (".env.example", False),
                                         ("backend.zip", True), ("recordings/a.txt", True),
                                         ("logs/runtime.log", True), ("services/app.py", False)])
def test_read_deny(path, denied):
    assert is_read_denied(path) is denied


def test_risk_classifier_uses_blueprint_and_cannot_be_argued_down():
    crit = {"services/agent_runtime/journeys/idv.py": RiskClass.R3, "frontend/**": RiskClass.R1}
    assert classify(["README.md"]).risk == RiskClass.R0
    assert classify(["frontend/src/App.tsx"], crit).risk == RiskClass.R1
    assert classify(["services/agent_runtime/journeys/idv.py"], crit).risk == RiskClass.R3
    assert classify(["requirements.txt"]).risk == RiskClass.R1
    assert classify([".forge/gates.yaml"]).risk == RiskClass.R3
    # an agent "arguing" for R0 has no effect; arguing upward does
    assert classify(["services/agent_runtime/journeys/idv.py"], crit, argued=RiskClass.R0).risk == RiskClass.R3
    assert classify(["README.md"], argued=RiskClass.R2).risk == RiskClass.R2


def _agent(id_, family, mission=None):
    return Actor(id=id_, kind=ActorKind.AGENT, model_family=family, mission_id=mission)


def test_independence_rules():
    builder = _agent("mission:M1", "anthropic", "M1")
    with pytest.raises(IndependenceViolation):
        check_review_independence(builder, builder, RiskClass.R1)
    with pytest.raises(IndependenceViolation):
        check_review_independence(builder, _agent("mission:M1-b", "anthropic", "M1"), RiskClass.R1)
    check_review_independence(builder, _agent("mission:M2", "anthropic", "M2"), RiskClass.R1)  # ok at R1
    with pytest.raises(IndependenceViolation):
        check_review_independence(builder, _agent("mission:M2", "anthropic", "M2"), RiskClass.R2)
    check_review_independence(builder, _agent("mission:M3", "openai", "M3"), RiskClass.R3)
    with pytest.raises(IndependenceViolation):
        check_review_independence(builder, _agent("mission:M4", None, "M4"), RiskClass.R1)


def test_only_humans_approve():
    check_approver(Actor(id="alice", kind=ActorKind.HUMAN))
    for kind in (ActorKind.AGENT, ActorKind.SYSTEM):
        with pytest.raises(IndependenceViolation):
            check_approver(Actor(id="x", kind=kind))
