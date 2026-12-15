"""Whim's learning loop: failures -> candidate lessons -> promoted ONLY if a held-out evaluation improves.

    python -m whim.learn collect <whim home> [...more homes]       # failures seen by Whim (feedback, exploits, ...)
    python -m whim.learn reflect                                   # propose itemised lessons (candidates.json)
    python -m whim.learn decide <baseline.json> <candidate.json>   # promote/reject from two evaluation results

The playbook is a versioned JSON list of itemised lessons (ACE-style additions, never a rewrite). The builder sees the
lessons whose tags match its story. A lesson is promoted only when an evaluation on tasks it was NOT learned from
shows more stories shipped-and-correct with no new false-greens (the DGM/SICA pattern); otherwise it is discarded.
Lessons are never learned from story text or repo content alone: only from Whim's own executed evidence.
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path

from whim import agent as A

ROOT = Path(os.environ.get("WHIM_LEARN_DIR", "D:/forge-bench/whim-learn"))
PLAYBOOK = Path(os.environ.get("WHIM_PLAYBOOK", str(ROOT / "playbook.json")))


def load_playbook(path: Path = PLAYBOOK) -> list[dict]:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else []


def lessons_for(story_text: str, path: Path = PLAYBOOK, limit: int = 8) -> str:
    """The playbook entries relevant to a story (tag words found in the story), as builder context."""
    text = story_text.lower()
    hits = [l for l in load_playbook(path) if any(t.lower() in text for t in l.get("tags", []))]
    return "\n".join(f"- {l['lesson']} (from {l.get('evidence', 'past failures')})" for l in hits[:limit])


def collect(homes: list[Path]) -> list[dict]:
    rows = []
    for home in homes:
        for ev in home.glob("stories/*/evidence.jsonl"):
            sid = ev.parent.name
            for line in ev.read_text(encoding="utf-8").splitlines():
                e = json.loads(line)
                if e.get("stage") in ("feedback", "exploit-review", "disputes", "faithful") or (
                        e.get("stage") == "build" and e.get("restored_protected")):
                    rows.append({"story": sid, **e})
            res = ev.parent / "result.json"
            if res.exists():
                r = json.loads(res.read_text(encoding="utf-8"))
                if not r.get("shipped"):
                    rows.append({"story": sid, "stage": "not_shipped", "reason": r.get("reason")})
    ROOT.mkdir(parents=True, exist_ok=True)
    (ROOT / "failures.json").write_text(json.dumps(rows, indent=1), encoding="utf-8")
    return rows


REFLECT_PROMPT = """You are Whim's REFLECTOR. Below is executed evidence of what went wrong while agents built software
stories (failing checks sent back to the builder, confirmed security exploits, withdrawn tests, unshipped stories).
Propose at most 8 short, general LESSONS that would have prevented REPEATED failures in future stories. Each lesson must
be concrete and actionable for a builder, apply beyond one story, and be supported by at least one item of evidence.
Do not restate generic advice ("write tests"). Do not include story-specific values.

Reply with ONLY a ```json block: {{"lessons": [{{"lesson": "...", "tags": ["<words that appear in stories where it
applies, e.g. token, date of birth, postcode, login>"], "evidence": "<story id + what failed>"}}]}}

EXISTING PLAYBOOK (do not repeat):
{playbook}

EVIDENCE:
{evidence}"""


def reflect() -> list[dict]:
    rows = json.loads((ROOT / "failures.json").read_text(encoding="utf-8"))
    ev = "\n".join(json.dumps(r)[:1200] for r in rows)[:60000]
    r = A.run_agent(REFLECT_PROMPT.format(playbook=json.dumps(load_playbook(), indent=1), evidence=ev or "(none)"),
                    ROOT, log=ROOT / "logs" / "reflector.jsonl", tools=None)
    cands = (A.json_block(r.text) or {}).get("lessons") or []
    for i, c in enumerate(cands):
        c["id"] = f"L{int(time.time())}-{i}"
    (ROOT / "candidates.json").write_text(json.dumps(cands, indent=1), encoding="utf-8")
    return cands


def decide(baseline_results: Path, candidate_results: Path) -> dict:
    """Promote the candidates into the playbook only if the held-out evaluation improved with no new false-greens."""
    def score(p: Path) -> tuple[int, int]:
        good = bad = 0
        for line in p.read_text(encoding="utf-8").splitlines():
            r = json.loads(line)
            if not r.get("valid"):
                continue
            for s in r.get("stories", []):
                good += bool(s.get("shipped") and s.get("story_pass"))
                bad += bool(s.get("false_green"))
        return good, bad
    (g0, b0), (g1, b1) = score(baseline_results), score(candidate_results)
    promote = g1 > g0 and b1 <= b0
    verdict = {"baseline": {"delivered": g0, "false_green": b0}, "candidate": {"delivered": g1, "false_green": b1},
               "promoted": promote, "at": time.strftime("%Y-%m-%dT%H:%M:%S")}
    if promote:
        book = load_playbook() + json.loads((ROOT / "candidates.json").read_text(encoding="utf-8"))
        PLAYBOOK.write_text(json.dumps(book, indent=1), encoding="utf-8")
    with (ROOT / "decisions.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(verdict) + "\n")
    return verdict


if __name__ == "__main__":
    cmd = sys.argv[1]
    if cmd == "collect":
        print(len(collect([Path(p) for p in sys.argv[2:]])), "failure records")
    elif cmd == "reflect":
        print(json.dumps(reflect(), indent=1))
    elif cmd == "decide":
        print(json.dumps(decide(Path(sys.argv[2]), Path(sys.argv[3])), indent=1))
