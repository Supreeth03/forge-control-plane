"""A later story may legitimately change an earlier behaviour: the old regression check is retired only after a
reviewed dispute (the builder cites [F#]; a fresh reviewer reads both briefs)."""
import json
from pathlib import Path

from test_whim import GOOD_ADD, brief_for, commit_all, exam, fake, project  # noqa: F401  (fixture re-export)


def test_a_later_story_can_supersede_an_earlier_regression_check_after_review(project, monkeypatch):
    root, m = project
    vis1 = 'from calc import add\n\ndef test_add():\n    """CLAUSE R1: adds"""\n    assert add(1, 2) == 3, "CLAUSE R1: x"\n'
    hid1 = ('from calc import add\n\ndef test_big():\n    """CLAUSE R1: adds bigger numbers"""\n'
            '    assert add(2, 2) == 4, "CLAUSE R1: expected 4"\n')
    vis2 = ('from calc import add\n\ndef test_cap():\n    """CLAUSE R1: result is capped at 3"""\n'
            '    assert add(2, 2) == 3, "CLAUSE R1: expected 3"\n')
    capped = '"""Calc."""\n\ndef add(a, b):\n    """Sum, capped at 3 (story S-2)."""\n    return min(a + b, 3)\n'
    seen = []
    monkeypatch.setattr(m.Session, "ask", fake(
        m, root, analyst={"S-1": brief_for("S-1", "- R1: When add is called, the system shall return a + b."),
                          "S-2": brief_for("S-2", "- R1: When add is called, the system shall return min(a + b, 3).")},
        architect={"S-1": exam(vis1, hid1), "S-2": exam(vis2)},
        builds=[(GOOD_ADD, ""), (capped, ""), (capped, 'DISPUTE [F1]: "the system shall return min(a + b, 3)"')],
        seen=seen))
    for sid in ("S-1", "S-2"):
        (root / f"{sid}.md").write_text(f"# {sid}: x\nx", encoding="utf-8")
    commit_all(root)
    assert m.main(["story", str(root / "S-1.md")]) == 0
    assert m.main(["story", str(root / "S-2.md")]) == 0
    assert any(r == "reviewer" and c.startswith("TASK: SUPERSEDE") for r, c in seen)
    home = Path(json.loads((root / ".whim" / "config.json").read_text())["home"])
    assert "test_big" not in next((home / "vault" / "S-1").glob("*hidden.py")).read_text()
