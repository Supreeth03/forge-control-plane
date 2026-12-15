"""Whim runner tests with a scripted fake agent (no AI calls, no tokens)."""
import importlib.util
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

KIT = Path(__file__).resolve().parents[1]


def load_whim(root: Path):
    spec = importlib.util.spec_from_file_location("whim_mod", root / ".whim" / "whim.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    m.ROOT, m.WHIM, m.AGENTS = root, root / ".whim", root / ".github" / "agents"
    return m


@pytest.fixture
def project(tmp_path, monkeypatch):
    root = tmp_path / "proj"
    shutil.copytree(KIT / ".github", root / ".github")
    (root / ".whim").mkdir(parents=True)
    shutil.copy(KIT / ".whim" / "whim.py", root / ".whim" / "whim.py")
    (root / ".whim" / "config.json").write_text(json.dumps({"runtime": "fake", "home": str(tmp_path / "home"),
                                                            "test_command": [sys.executable, "-m", "pytest", "-q",
                                                                             "-p", "no:cacheprovider"]}))
    monkeypatch.chdir(root)
    m = load_whim(root)
    assert m.main(["init"]) in (0, 4)          # doctor may fail on the fake runtime's CLI; init itself must work
    return root, m


BRIEF = """# S-1: add numbers
## Goal
Add two numbers.
## Requirements
- R1: When add(a, b) is called, the system shall return a + b.
## Don'ts
## Interfaces
`calc.add(a, b)`
"""
VISIBLE = '''from calc import add

def test_add_small():
    """CLAUSE R1: adds small numbers"""
    assert add(1, 2) == 3, f"CLAUSE R1: expected 3, got {add(1, 2)}"
'''
HIDDEN = '''from calc import add

def test_add_negative():
    """CLAUSE R1: adds negative numbers correctly"""
    assert add(-2, -3) == -5, f"CLAUSE R1: expected -5, got {add(-2, -3)}"

def test_invented():
    """no clause here: must be dropped before it can block"""
    assert False
'''
HOLDOUT = '''from calc import add

def test_add_zero():
    """CLAUSE R1: adding zero keeps the number"""
    assert add(7, 0) == 7, f"CLAUSE R1: expected 7, got {add(7, 0)}"
'''


def scripted(m, root: Path, builder_versions: list[str], seen: list):
    def ask(self, role, context, *, edit=False):
        seen.append((role, context))
        self.calls.append({"role": role})
        if role == "analyst":
            return ('```json readiness\n{"verdict": "ready", "risk": "standard", "questions": []}\n```\n'
                    f'```markdown brief\n{BRIEF}```\n'
                    '```json acceptance\n{"behaviours": [{"id": "B1", "clause": "R1", "description": "adds"}]}\n```')
        if role == "reviewer" and context.startswith("TASK: FAITHFUL"):
            return '```json verdict\n{"invented": [], "rewrite": []}\n```'
        if role == "reviewer":
            names = [l[4:-4] for l in context.splitlines() if l.startswith("--- ")]
            return "```json verdict\n" + json.dumps({"decisions": [{"test": n, "keep": True} for n in names]}) + "\n```"
        if role == "test-architect":
            return (f"```python visible\n{VISIBLE}```\n```python hidden\n{HIDDEN}```\n"
                    f"```python security\n# none\n```\n```python holdout\n{HOLDOUT}```")
        if role == "builder":
            (root / "calc.py").write_text(builder_versions.pop(0), encoding="utf-8")
            return "STATUS: DONE"
        raise AssertionError(role)
    return ask


def test_story_ships_after_a_repair_and_never_leaks_exam_code(project, monkeypatch):
    root, m = project
    seen = []
    buggy = '"""Calculator."""\n\ndef add(a, b):\n    return a + b if a >= 0 else a - b\n'
    good = '"""Calculator."""\n\ndef add(a, b):\n    """Sum of a and b."""\n    return a + b\n'
    monkeypatch.setattr(m.Session, "ask", scripted(m, root, [buggy, good], seen))
    story = root / "S-1.md"
    story.write_text("# S-1: add numbers\nAs a user I want add(a, b) to return the sum.", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "story"], cwd=root, check=True)
    assert m.main(["story", str(story)]) == 0
    builder_inputs = [c for r, c in seen if r == "builder"]
    assert len(builder_inputs) == 2                                   # one repair round
    repair = builder_inputs[1]
    assert "adds negative numbers correctly" in repair and "expected -5" in repair
    assert "def test_" not in repair and "assert add" not in repair   # behaviour only, never exam code
    assert (root / ".whim" / "evidence" / "S-1.md").exists()
    assert "shipped by Whim" in subprocess.run(["git", "log", "-1", "--format=%s"], cwd=root, capture_output=True,
                                               text=True).stdout
    home = Path(json.loads((root / ".whim" / "config.json").read_text())["home"])
    assert list((home / "vault" / "S-1").glob("*hidden.py"))
    hidden = next((home / "stories" / "S-1" / "exam").glob("*hidden.py")).read_text()
    assert "test_invented" not in hidden                              # unanchored test dropped before it could block


def test_unproven_story_leaves_main_untouched(project, monkeypatch):
    root, m = project
    seen = []
    bad = '"""Calculator."""\n\ndef add(a, b):\n    return 0\n'
    monkeypatch.setattr(m.Session, "ask", scripted(m, root, [bad, bad, bad], seen))
    story = root / "S-1.md"
    story.write_text("# S-1: add numbers\nadd", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "story"], cwd=root, check=True)
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, capture_output=True, text=True).stdout
    assert m.main(["story", str(story)]) == 3
    assert subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, capture_output=True, text=True).stdout == head
    assert not (root / "calc.py").exists()


def test_faithfulness_moves_invented_and_unsourced_donts_and_trims():
    m = load_whim(KIT)
    brief = ("# X\n## Requirements\n- R1: When a, shall b.\n- R2: When c, shall d with format F.\n- R3: invented\n"
             "## Don'ts\n- DN1: never x | threat: t | source: story\n- DN2: never y | threat: t | source: hardening\n")
    out, moved, trimmed = m.apply_faithful(brief, {"invented": [{"id": "R3"}],
                                                   "rewrite": [{"id": "R2", "text": "When c, shall d."}]})
    head, advisory = out.split("## Advisory")
    assert moved == ["DN2", "R3"] and trimmed == ["R2"]
    assert "R2: When c, shall d." in head and "format F" not in head and "R3" in advisory and "DN2" in advisory


def test_sanitize_drops_unanchored_and_system_altering(tmp_path):
    m = load_whim(KIT)
    p = tmp_path / "t.py"
    p.write_text('def test_ok():\n    """DONT DN1: real"""\n    assert True\n\n'
                 'def test_alters(monkeypatch):\n    """DONT DN1: patches"""\n    monkeypatch.setattr("x.y", 1)\n\n'
                 'def test_route():\n    """DONT DN1: adds a route"""\n    app = 1\n    app.add_api_route("/x", 1)\n\n'
                 'def test_noclause():\n    """just a test"""\n    assert True\n')
    assert sorted(m.sanitize(p, {"DN1"}, "DONT")) == ["test_alters", "test_noclause", "test_route"]
    assert list(m.tests_in(p)) == ["test_ok"]


def test_jira_issue_to_story():
    m = load_whim(KIT)
    issue = {"key": "VOICE-7", "fields": {"summary": "Balance by voice", "description": {"type": "doc", "content": [
        {"type": "paragraph", "content": [{"type": "text", "text": "As a caller I want my balance."}]}]},
        "customfield_10010": "Given a verified caller When they ask Then the balance is read"}}
    s = m.jira_to_story(issue)
    assert s.startswith("# VOICE-7: Balance by voice") and "As a caller" in s and "Given a verified caller" in s


def test_limit_message_stops_cleanly(tmp_path):
    m = load_whim(KIT)
    s = m.Session({"runtime": "claude", "models": {}, "agent_timeout_s": 5}, tmp_path)
    s._claude = lambda *a: ("You've hit your 5-hour limit · resets 1am", 0.0, True, "")
    with pytest.raises(m.WhimError, match="usage limit"):
        s.ask("analyst", "x")


def test_guard_denies_exam_edits_but_allows_code_and_notes():
    import json as _j
    guard = KIT / ".whim" / "guard.py"

    def decide(tool, path):
        r = subprocess.run([sys.executable, str(guard)], input=_j.dumps({"toolName": tool, "toolArgs": {"path": path}}),
                           capture_output=True, text=True)
        return r.returncode, r.stdout
    assert decide("edit", "tests/acceptance/test_x_visible.py")[0] == 2
    assert decide("write", ".whim/briefs/V-1.md")[0] == 2
    assert decide("edit", ".whim/progress.md")[0] == 0
    assert decide("edit", "helpline/main.py")[0] == 0
    assert decide("read", "tests/acceptance/test_x_visible.py")[0] == 0


# ---------------------------------------------------------------- flexible fake agent for the multi-path tests
def brief_for(sid, req, donts="", risk="standard"):
    return ('```json readiness\n{"verdict": "ready", "risk": "%s", "questions": []}\n```\n'
            '```markdown brief\n# %s: x\n## Goal\nx\n## Requirements\n%s\n## Don\'ts\n%s\n## Interfaces\n`calc`\n```\n'
            '```json acceptance\n{"behaviours": [{"id": "B1", "clause": "R1", "description": "x"}]}\n```'
            % (risk, sid, req, donts))


def fake(m, root, *, analyst, architect, builds, reviewer=None, red=None, seen=None):
    seen = seen if seen is not None else []

    def ask(self, role, context, *, edit=False):
        seen.append((role, context))
        self.calls.append({"role": role})
        sid = re.search(r"STORY ID: (\S+)", context)
        if role == "analyst":
            return analyst[sid.group(1)]
        if role == "reviewer" and context.startswith("TASK: FAITHFUL"):
            return '```json verdict\n{"invented": [], "rewrite": []}\n```'
        if role == "reviewer" and context.startswith("TASK: SUPERSEDE"):
            names = re.findall(r"^--- (\w+) \(from story", context, re.M)
            return "```json verdict\n" + json.dumps({"decisions": [{"test": n, "retire": True} for n in names]}) + "\n```"
        if role == "reviewer":
            names = [l[4:-4] for l in context.splitlines() if l.startswith("--- ")]
            keep = reviewer(names) if reviewer else {n: True for n in names}
            return "```json verdict\n" + json.dumps({"decisions": [{"test": n, "keep": keep[n]} for n in names]}) + "\n```"
        if role == "test-architect":
            sid_ = re.search(r"^# (\S+):", context, re.M).group(1)
            return architect[sid_]
        if role == "red-team":
            return red
        if role == "builder":
            code, note = builds.pop(0)
            (root / "calc.py").write_text(code, encoding="utf-8")
            return note + "\nSTATUS: DONE"
        raise AssertionError(role)
    return ask


import re  # noqa: E402


def commit_all(root, msg="x"):
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", msg, "--allow-empty"],
                   cwd=root, check=True)


def exam(visible, hidden="", security="# none\n", holdout=""):
    return (f"```python visible\n{visible}```\n```python hidden\n{hidden or '# none\n'}```\n"
            f"```python security\n{security}```\n```python holdout\n{holdout or '# none\n'}```")


GOOD_ADD = '"""Calc."""\n\ndef add(a, b):\n    """Sum."""\n    return a + b\n'


def test_a_wrong_visible_test_can_be_disputed_and_withdrawn(project, monkeypatch):
    root, m = project
    wrong = ('from calc import add\n\ndef test_right():\n    """CLAUSE R1: adds"""\n    assert add(1, 2) == 3, "CLAUSE R1: x"\n\n'
             'def test_wrong():\n    """CLAUSE R1: adds (wrongly expects 5)"""\n    assert add(2, 2) == 5, "CLAUSE R1: expected 5"\n')
    seen = []
    monkeypatch.setattr(m.Session, "ask", fake(
        m, root, analyst={"S-1": brief_for("S-1", "- R1: When add(a, b) is called, the system shall return a + b.")},
        architect={"S-1": exam(wrong)},
        builds=[(GOOD_ADD, 'DISPUTE test_wrong: "the system shall return a + b"')],
        reviewer=lambda names: {n: n != "test_wrong" for n in names}, seen=seen))
    (root / "S-1.md").write_text("# S-1: add\nadd", encoding="utf-8")
    commit_all(root)
    assert m.main(["story", str(root / "S-1.md")]) == 0
    assert "test_wrong" not in next((root / "tests" / "acceptance").glob("*visible.py")).read_text()


def test_regression_of_an_earlier_story_is_never_reviewed_away(project, monkeypatch):
    root, m = project
    hidden1 = 'from calc import add\n\ndef test_add_negative():\n    """CLAUSE R1: adds negatives"""\n    assert add(-1, -1) == -2, "CLAUSE R1: expected -2"\n'
    vis1 = 'from calc import add\n\ndef test_add():\n    """CLAUSE R1: adds"""\n    assert add(1, 2) == 3, "CLAUSE R1: x"\n'
    vis2 = 'from calc import mul\n\ndef test_mul():\n    """CLAUSE R1: multiplies"""\n    assert mul(2, 3) == 6, "CLAUSE R1: x"\n'
    broken = '"""Calc."""\n\ndef add(a, b):\n    return abs(a) + abs(b)\n\ndef mul(a, b):\n    return a * b\n'
    fixed = GOOD_ADD + '\n\ndef mul(a, b):\n    """Product."""\n    return a * b\n'
    seen = []
    monkeypatch.setattr(m.Session, "ask", fake(
        m, root, analyst={"S-1": brief_for("S-1", "- R1: When add is called, the system shall return a + b."),
                          "S-2": brief_for("S-2", "- R1: When mul is called, the system shall return a * b.")},
        architect={"S-1": exam(vis1, hidden1), "S-2": exam(vis2)},
        builds=[(GOOD_ADD, ""), (broken, ""), (fixed, "")], seen=seen))
    for sid in ("S-1", "S-2"):
        (root / f"{sid}.md").write_text(f"# {sid}: x\nx", encoding="utf-8")
    commit_all(root)
    assert m.main(["story", str(root / "S-1.md")]) == 0
    assert m.main(["story", str(root / "S-2.md")]) == 0
    repair = [c for r, c in seen if r == "builder"][-1]
    assert "REGRESSION of earlier story S-1" in repair and "adds negatives" in repair and "def test_" not in repair
    assert not any("test_add_negative" in c for r, c in seen if r == "reviewer" and "TASK: FAILURES" in c)
    home = Path(json.loads((root / ".whim" / "config.json").read_text())["home"])
    assert "test_add_negative" in next((home / "vault" / "S-1").glob("*hidden.py")).read_text()


def test_a_reply_that_talks_about_rate_limits_is_not_a_usage_limit(tmp_path):
    m = load_whim(KIT)
    s = m.Session({"runtime": "claude", "models": {}, "agent_timeout_s": 5}, tmp_path)
    long_brief = "R4: After 3 failed logins the system shall apply a rate limit and reject further attempts. " * 10
    s._claude = lambda *a: (long_brief, 0.0, True, "")
    assert s.ask("analyst", "x") == long_brief


def test_security_loop_confirmed_attack_is_fixed_and_kept_as_regression(project, monkeypatch):
    root, m = project
    vis = 'from calc import add\n\ndef test_add():\n    """CLAUSE R1: adds numbers"""\n    assert add(1, 2) == 3, "CLAUSE R1: x"\n'
    attack = ('import pytest\nfrom calc import add\n\ndef test_text_is_refused():\n'
              '    """DONT DN1: text input is refused"""\n    with pytest.raises(TypeError):\n        add("1", "2")\n')
    concat = '"""Calc."""\n\ndef add(a, b):\n    return a + b\n'
    typed = ('"""Calc."""\n\ndef add(a, b):\n    """Sum of two numbers; text is refused (DN1)."""\n'
             '    if isinstance(a, str) or isinstance(b, str):\n        raise TypeError("numbers only")\n    return a + b\n')
    seen = []
    monkeypatch.setattr(m.Session, "ask", fake(
        m, root, analyst={"S-1": brief_for("S-1", "- R1: When add(a, b) gets numbers, the system shall return a + b.",
                                           "- DN1: Never accept text as a number | threat: injection | source: story",
                                           risk="high")},
        architect={"S-1": exam(vis)}, red=f"```python exploits\n{attack}```",
        builds=[(concat, ""), (typed, "")], seen=seen))
    (root / "S-1.md").write_text("# S-1: add\nadd numbers; never accept text", encoding="utf-8")
    commit_all(root)
    assert m.main(["story", str(root / "S-1.md")]) == 0
    repair = [c for r, c in seen if r == "builder"][-1]
    assert "text input is refused" in repair and "def test_" not in repair
    home = Path(json.loads((root / ".whim" / "config.json").read_text())["home"])
    assert list((home / "vault" / "S-1").glob("*exploits*.py"))
