# Whim for GitHub Copilot

Whim turns a Jira story into code that is **proven** correct and secure, not just claimed to be. One builder agent
has full freedom over the design; Whim proves the result by running it. **Nothing blocks unless a check fails when
run AND is backed by a sentence of the story's brief** (a fresh reviewer confirms every failing hidden test or attack
first). Opinions never block, so it is rigorous without being stuck.

```
story -> READY + BRIEF -> FAITHFUL check -> EXAM (visible / hidden / security / holdout tests, written from the brief)
      -> BUILD (one agent, free design) -> CORRECT? -> SECURE? (red team, high-risk stories) -> HOLDOUT -> SHIP + evidence
               ^------------- failures come back as behaviour + expected/actual, never test code -------------|
```

## Install into a repository (copy these)

| Copy | What it is |
|---|---|
| `.github/agents/whim-*.agent.md` | the 5 roles: analyst, reviewer, test-architect, builder, red-team (Copilot custom agents) |
| `.github/skills/whim-story/`, `.github/skills/whim-story-ready/` | Copilot skills: "build this story", "is this story ready?" |
| `.github/copilot-instructions.md` | the team's standards: correct, secure, simple, clean, commented |
| `.whim/whim.py` | the runner: one Python file, standard library only |
| `.whim/config.json`, `.whim/JIRA_TEMPLATE.md` | settings and the story template |
| `.github/hooks/whim-guard.json`, `.whim/guard.py` | Copilot hook: agents cannot edit the exam or Whim's files |

Then, in the repository: `python .whim/whim.py init` (greenfield: creates the git repo and folders) and
`python .whim/whim.py doctor --live` (the `--live` probes make two tiny Copilot calls to prove reading and writing work).

Notes: the guard hook applies to every Copilot session in the repository, so edit `.whim/config.json` by hand. The
terminal route is the reliable one; starting a 6-10 minute run from chat through the skill is supported but untested.

## Use it

- **In Copilot chat (VS Code or CLI):** "Build story VOICE-12 with Whim" (paste the story or attach the Jira JSON).
  The `whim-story` skill saves it in the template and runs the runner. "Is this story ready?" uses `whim-story-ready`.
- **In a terminal:** `python .whim/whim.py story stories/VOICE-12.md` (`--ask` stops with the product owner's questions
  instead of proceeding on stated assumptions). Jira export: `python .whim/whim.py jira issue.json -o stories/VOICE-12.md`.
- Exit codes: 0 shipped, 2 needs answers, 3 not proven, 4 setup or usage problem. Evidence: `.whim/evidence/<KEY>.md`.

## Keep token use low (config.json)

- `models`: give the checking roles (`analyst`, `reviewer`) a cheaper model and the doing roles (`builder`,
  `test-architect`, `red-team`) a strong one. `null` = Copilot's default. Pick from the models your plan allows.
- `red_team: "auto"` runs attacks only on high-risk stories (auth, personal data, payments, secrets).
- `max_repair_rounds: 2` and `exam_caps` bound the work per story. A typical story is 6-9 agent calls.
- Copilot reports no cost per call; the evidence records the number of calls per story as the usage measure.

## What is guaranteed, and where

- **Runner mode (terminal or the skill):** the hidden exam lives OUTSIDE the repository (`~/.whim/<repo>`), and each
  agent call gets only its own input folder, so the builder cannot see the exam. Changes to `tests/acceptance/` or
  `.whim/` by the builder are reverted. Code ships only when every check passes, including the final holdout.
- **Hand-driven chat without the runner:** the agents follow the same rules, but nothing enforces them. Use the runner.
- Tests run locally (`test_command`) or in a container (`docker_image`) for a fixed environment.

## Learning loop

`python .whim/whim.py learn reflect` turns Whim's executed failures into candidate lessons
(`.whim/playbook.candidates.json`). A lesson reaches the builder only after a human promotes it:
`python .whim/whim.py learn promote <id> --approve`. Lessons are never learned from story text alone.

## Status (honest)

- Tested here: the runner with a scripted fake agent (7 unit tests in `tests_kit/`, no tokens), and with the Claude
  Code runtime on 3 real greenfield stories of a voice-helpline service (call sessions with tokens, conversation turns,
  identity and verification): all 3 shipped first time (5-6 agent calls, $1.11-$1.75 each, about 6-10 minutes), and
  all 43 independent grader tests written by another model from the stories alone pass on the shipped code. One
  wrong hidden test was caught by the reviewer and withdrawn instead of blocking correct code.
- Optional scanners are used when installed: gitleaks (a committed secret blocks the story) and semgrep (advice).
- **The Copilot runtime is written from GitHub's documentation and NOT yet run** (no Copilot CLI on the build
  machine). First run `python .whim/whim.py doctor`, then one small story, and check that the builder's file edits
  land and the output is parsed.
