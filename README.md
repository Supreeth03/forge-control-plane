# FORGE

**An engineering control plane that lets coding agents (Claude Code, Codex, GitHub Copilot) build, verify and evolve software, and never lets them approve their own work.**

> Agents propose; FORGE disposes.

This repository contains two things that came out of one research arc:

- **FORGE**: a heavyweight, evidence-first control plane (`src/forge`), built and measured honestly.
- **Whim**: a lighter redesign (`src/whim`, `whim-kit/`) created after FORGE's own benchmark showed it blocked too many honest changes.

## Why

Coding agents are fast, but nothing stops one from marking its own homework: weakening a test, deleting an assertion, leaking a secret or declaring victory. FORGE separates duties so the agent that writes code can never be the one that certifies it, and keeps tamper-evident proof of every decision.

## Architecture

```mermaid
flowchart TB
    H[Human approver - terminal plus one-time popup code]
    subgraph Control["FORGE control plane"]
        WI[Work item and contract]
        LC[Durable lifecycle on DBOS - crash-safe, resumable]
        POL[Policy and risk tiers R0 to R3]
        GATES[Gates: tests, security, review, evidence complete]
        LED[(Hash-chained evidence ledger)]
    end
    subgraph Agents["Agent runtimes behind one port"]
        B[Builder agent]
        R[Cross-family reviewer]
        T[Independent test author]
    end
    subgraph Sandbox["Isolation"]
        WT[Git worktree per mission]
        DK[Docker sandbox - no network, read-only mounts]
        AUD[Diff audit - 35 plus rules]
        SEC[Scanners: gitleaks, semgrep, pip-audit, npm audit]
    end
    WI --> LC --> POL
    LC --> T --> B
    B --> WT --> DK --> AUD
    DK --> SEC
    AUD --> GATES
    SEC --> GATES
    R --> GATES
    GATES --> LED
    GATES --> H
    H -->|approve| MERGE[Fast-forward merge]
    LED -. verify chain .-> H
```

Work-item pipeline: contract, independent public and hidden tests (red bar first), builder repair ladder, container verification, cross-family review, gates, readiness report, human approval and merge.

## Components

| Concern | Where | Notes |
|---|---|---|
| Separation of duties, policy, gates | `src/forge/kernel`, `src/forge/policy` | Builder never certifies; risk tiers add mandatory checks |
| Evidence and audit | `src/forge/ledger` | Hash-chained, verifiable with `forge ledger verify` |
| Agent runtimes | `src/forge/runtimes` | Claude Code and Codex live; Copilot adapter |
| Isolation | `src/forge/sandbox.py`, `src/forge/missions` | Worktrees, Docker without network, diff audit |
| Security | `src/forge/security` | Scanner evidence, secret preflight, refusal to init on tracked secrets |
| Evals | `src/forge/evals`, `benchmarks/` | Deterministic trace assertions, Wilson intervals, self-mutation, held-out cheat audits |
| Memory and context | `src/forge/blueprint`, `src/forge/onboarding` | Deterministic, file-cited blueprint and drift detection |
| Whim | `src/whim`, `whim-kit/` | One free builder agent; blocks only when a check fails when run and is backed by a sentence of the brief |

## Stack

Python 3.12, DBOS (durable workflows), Pydantic, Typer, PyYAML, Docker, Git worktrees, pytest.

## Results

Measured on this repository (details in [`EVALUATION.md`](EVALUATION.md)):

- 240 guarantee tests pass, plus 1 strict expected failure.
- Self-mutation: 38 of 38 deliberate breakages of FORGE were caught by its own tests.
- Independent cheat catalogues, written by separate agent sessions: the first round caught 59% of cheats while wrongly blocking 26% of honest changes; after fixes a fresh set caught 83% with 4.5% wrongly blocked. Real honest code (49 files) produced 0 false blocks.

Head-to-head benchmark on a six-task brownfield suite, 3 repetitions per arm (valid runs only):

| Arm | Stories shipped | False greens | Cost per shipped story |
|---|---|---|---|
| Bare agent | 18 / 18 | 0 | about $0.24 |
| Spec-driven kit | 18 / 18 | 2 | about $1.06 |
| FORGE | 5 / 18 | 12 honest builds falsely blocked | about $0.86 |

FORGE was the safest and the least useful: it over-blocked. That negative result is why Whim exists. Whim's own comparison is not reported here because its final replication did not finish.

## Quick start

```bash
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
forge preflight /path/to/repo          # safety checks before an agent reads a repo
forge init /path/to/repo               # refuses on critical findings
forge onboard /path/to/repo            # preflight, init, blueprint, baseline, report
forge ledger verify                    # check the evidence chain
pytest                                 # full suite
pytest -m guarantee                    # safety guarantees only
python benchmarks/self_mutation.py     # do the tests catch a broken FORGE?
```

FORGE keeps its state in `FORGE_HOME` (default `~/.forge-home`), outside every project repository. Whim installs into a repository by copying files, see [`whim-kit/README.md`](whim-kit/README.md).

## Limits

- The approval mechanism is proof-of-concept grade.
- Phases for recovery drills, governed knowledge evolution and production bridges are planned, not built.
- Benchmark samples are small (18 trials per arm).

## Docs

Architecture and design notes are in [`docs/`](docs), starting with [`docs/12-forge-explained-simply.md`](docs/12-forge-explained-simply.md).

## License

MIT. See `LICENSE`.
