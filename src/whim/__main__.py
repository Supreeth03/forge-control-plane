"""Whim command line.

    python -m whim new <repo> --image <test image>
    python -m whim story <repo> <story.md> <STORY-ID> --home <whim home> [--ask]   (default: answer own questions)
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from whim import pipeline as P


def main() -> None:
    ap = argparse.ArgumentParser(prog="whim")
    sub = ap.add_subparsers(dest="cmd", required=True)
    n = sub.add_parser("new"); n.add_argument("repo"); n.add_argument("--image", required=True)
    s = sub.add_parser("story"); s.add_argument("repo"); s.add_argument("story"); s.add_argument("id")
    s.add_argument("--home", required=True); s.add_argument("--ask", action="store_true",
                                                             help="stop with questions instead of assuming")
    a = ap.parse_args()
    if a.cmd == "new":
        P.new_project(Path(a.repo), a.image)
        print(f"created {a.repo}")
    else:
        res = P.run_story(Path(a.repo), Path(a.home), a.id, Path(a.story).read_text(encoding="utf-8"),
                          answer_with_assumptions=not a.ask)
        print("WHIM_RESULT " + json.dumps({k: v for k, v in res.items() if k != "sessions"}))


if __name__ == "__main__":
    main()
