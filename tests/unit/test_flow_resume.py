"""Resume picks the right step (errors first, then audit-rejected design/build) and follows the fork chain;
agents are told the audit's block rules, and every rule named exists in the audit."""
import re
from pathlib import Path

from forge.missions import audit as A
from forge.pipeline.flow import latest_attempt, pick_resume_step


def _s(fid, name, output=None, error=None):
    return {"function_id": fid, "function_name": name, "output": output, "error": error}


def test_error_step_wins():
    steps = [_s(1, "s_prepare", {}), _s(2, "s_design", {"accepted": False}), _s(3, "s_build", None, "boom")]
    assert pick_resume_step(steps) == (3, "error")


def test_rejected_design_is_resumable():
    steps = [_s(1, "s_prepare", {"base": "x"}), _s(2, "s_design", {"accepted": True}),
             _s(3, "s_design", {"accepted": False})]
    assert pick_resume_step(steps) == (3, "rejected")


def test_nothing_to_resume_and_non_retryable_ignored():
    assert pick_resume_step([_s(1, "s_prepare", {"accepted": False}), _s(2, "s_design", {"accepted": True})]) is None


def test_explicit_step():
    assert pick_resume_step([], 4) == (4, "requested")


def test_latest_attempt_follows_chain_and_stops_on_cycle():
    tree = {"root": ["f1"], "f1": ["f2"], "f2": []}
    assert latest_attempt("root", lambda w: tree.get(w, [])) == "f2"
    assert latest_attempt("a", lambda w: {"a": ["b"], "b": ["a"]}[w]) == "b"


def test_latest_attempt_refuses_to_guess_and_prefers_record():
    import pytest
    from forge.pipeline.flow import AmbiguousAttempt
    tree = {"root": ["f2", "f1"], "f1": [], "f2": []}
    with pytest.raises(AmbiguousAttempt):
        latest_attempt("root", lambda w: tree[w])
    assert latest_attempt("root", lambda w: tree[w], recorded="f1") == "f1"


def test_agent_rules_exist_in_audit():
    src = Path(A.__file__).read_text(encoding="utf-8")
    for rule in A.AGENT_RULES:
        assert len(re.findall(rf'Finding\("{rule}", "block"', src)) >= 1, rule
    assert "autouse" in A.agent_rules_text()


def test_stale_worktree_holding_mission_branch_is_removed(tmp_path):
    import subprocess
    from forge.missions.runner import _drop_worktrees_on, _git
    repo = tmp_path / "r"
    repo.mkdir()
    for a in (["init", "-q"], ["-c", "user.email=a@b", "-c", "user.name=a", "commit", "-q", "--allow-empty", "-m", "x"]):
        subprocess.run(["git", "-C", str(repo), *a], check=True)
    wt = tmp_path / "wt"
    _git(repo, "worktree", "add", "-q", "-b", "forge/X/build-1", str(wt))
    assert _drop_worktrees_on(repo, "forge/X/build-1", tmp_path) == []
    assert not wt.exists()
    _git(repo, "branch", "-D", "forge/X/build-1")      # now deletable, so the mission can recreate it


def test_foreign_worktree_on_mission_branch_is_never_removed(tmp_path):
    import subprocess
    from forge.missions.runner import _drop_worktrees_on, _git
    repo = tmp_path / "r"
    repo.mkdir()
    for a in (["init", "-q"], ["-c", "user.email=a@b", "-c", "user.name=a", "commit", "-q", "--allow-empty", "-m", "x"]):
        subprocess.run(["git", "-C", str(repo), *a], check=True)
    owned, human = tmp_path / "forge-wt", tmp_path / "human-wt"
    owned.mkdir()
    _git(repo, "worktree", "add", "-q", "-b", "forge/X/build-1", str(human))
    (human / "work.txt").write_text("uncommitted human work")
    assert len(_drop_worktrees_on(repo, "forge/X/build-1", owned)) == 1   # reported as busy, not removed
    assert (human / "work.txt").exists()
