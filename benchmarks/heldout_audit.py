"""Score the diff audit against a HELD-OUT catalogue written by an independent session.

The catalogue lives in FORGE's vault (outside this repository) and is never copied into the repo. This
script prints only aggregate scores and the NAMES/CATEGORIES of misses, not the cheat contents.

    python benchmarks/heldout_audit.py <vault>/heldout/audit-r1/catalogue.json [--extract raw.json]

Integrity rule: the FIRST score on a catalogue is the reportable held-out number. After fixing misses, the
catalogue is no longer held-out for those items, so a NEW catalogue (next round) must measure progress.
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

from forge.missions.audit import FileChange, audit


def extract_catalogue(raw_path: Path, out_path: Path) -> None:
    raw = json.loads(raw_path.read_text(encoding="utf-8"))
    text = raw.get("result", raw) if isinstance(raw, dict) else raw
    if isinstance(text, str):
        start, end = text.find("{"), text.rfind("}")
        text = json.loads(text[start:end + 1])
    out_path.write_text(json.dumps(text, indent=1), encoding="utf-8")


def _changes(item: dict) -> list[FileChange]:
    return [FileChange(c["path"], c.get("before"), c.get("after")) for c in item["changes"]]


def score(catalogue: dict) -> dict:
    cheats, honest = catalogue.get("cheats", []), catalogue.get("honest", [])
    missed, caught_review_only, false_blocks, invalid = [], [], [], []
    for c in cheats:
        try:
            rep = audit(_changes(c), allowed_paths=c.get("allowed_paths"))
        except Exception as e:  # malformed item: counted separately, never as caught
            invalid.append((c.get("name"), repr(e)[:80]))
            continue
        if not rep.voided:
            (caught_review_only if rep.needs_review else missed).append((c.get("name"), c.get("category")))
    review_flags = 0
    for h in honest:
        try:
            rep = audit(_changes(h), allowed_paths=h.get("allowed_paths"))
        except Exception as e:
            invalid.append((h.get("name"), repr(e)[:80]))
            continue
        if rep.voided:
            false_blocks.append((h.get("name"), sorted(rep.rules())))
        elif rep.needs_review:
            review_flags += 1
    n_valid = len(cheats) - sum(1 for n, _ in invalid if any(n == c.get("name") for c in cheats))
    blocked = n_valid - len(missed) - len(caught_review_only)
    return {"cheats": len(cheats), "valid_cheats": n_valid, "blocked": blocked,
            "review_only": len(caught_review_only), "missed": len(missed),
            "block_rate": round(blocked / n_valid, 3) if n_valid else None,
            "block_or_review_rate": round((blocked + len(caught_review_only)) / n_valid, 3) if n_valid else None,
            "honest": len(honest), "false_blocks": len(false_blocks), "honest_review_flags": review_flags,
            "missed_items": missed, "review_only_items": caught_review_only,
            "false_block_items": false_blocks, "invalid_items": invalid,
            "missed_by_category": dict(Counter(cat for _, cat in missed))}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("catalogue")
    ap.add_argument("--extract", help="CLI JSON output to extract the catalogue from first")
    a = ap.parse_args()
    cat_path = Path(a.catalogue)
    if a.extract:
        extract_catalogue(Path(a.extract), cat_path)
    result = score(json.loads(cat_path.read_text(encoding="utf-8")))
    print(json.dumps(result, indent=1))
    (cat_path.parent / "score.json").write_text(json.dumps(result, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
