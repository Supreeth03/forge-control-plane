---
name: whim-story
description: Build a Jira story with Whim (readiness check, brief, independent tests, build, proof of correctness and security, evidence). Use when asked to build, implement or deliver a Jira story, ticket or user story in this repository.
---
# Build a story with Whim

Whim's runner does the work and the proof; you only start it and report back. Do not implement the story yourself.

1. Get the story into a file in `stories/` using the template in `.whim/JIRA_TEMPLATE.md`:
   - pasted text: save it as `stories/<KEY>.md` with a `# <KEY>: <title>` first line;
   - a Jira issue export (JSON): `python .whim/whim.py jira <issue.json> -o stories/<KEY>.md`.
2. Commit any pending changes (Whim refuses to start on a dirty tree), then run:
   `python .whim/whim.py story stories/<KEY>.md`
   Add `--ask` to stop and return the readiness questions instead of proceeding on stated assumptions.
3. Report the result line `WHIM_RESULT {...}` in plain words:
   - exit 0: shipped. Point to `.whim/evidence/<KEY>.md` and the commit.
   - exit 2: the product owner must answer the listed questions; show them.
   - exit 3: not proven within the repair rounds; show the last failing checks from the evidence.
   - exit 4: setup or usage-limit problem; show the message and suggest `python .whim/whim.py doctor`.

Never edit `tests/acceptance/` or `.whim/` to make a story pass.
