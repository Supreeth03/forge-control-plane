# 5. The Development Lifecycle: Jira Intake → Release

One durable workflow per work item. Stages are fixed and coarse. What happens *inside* a stage is dynamic
(agent missions, plan DAGs), and **which stages are mandatory depends on the risk class**. Every stage ends in a
gate (deterministic rules over evidence, plus approval where required) and writes artifacts to the ledger.

```
 S0 Intake ─► S1 Triage & risk ─► S2 Understand ─► S3 Clarify ─► S4 Contract ─► S5 Design* ─► S6 Plan
                                                                                                  │
 S13 Learn ◄─ S12 Operate ◄─ S11 Release ◄─ S10 Readiness ◄─ S9 Verify ◄─ S8 Build (TDD) ◄─ S7 Test design
                                                    ▲              │
                                                    └─ S9r Recover (bounded) ◄─┘          (*R2+ only)
```

| Stage | Purpose | Main actors | Output artifacts | Gate (examples) |
|---|---|---|---|---|
| **S0 Intake** | Normalise a Jira story, idea, bug or incident into a `WorkItem`. Text is untrusted and fenced | Tracker adapter | `work_item.json` (+ link back to Jira) | Schema valid; no secrets in the text (scan) |
| **S1 Triage & risk** | Map to blueprint elements; compute risk class R0–R3; estimate size; detect duplicates and conflicts with in-flight work | Deterministic classifier; Analyst may argue upward | `triage.yaml`: touched elements, risk class with reasons | Class computed; R3 notifies the human |
| **S2 Understand** | Impact analysis: affected components, invariants, tests, evals, open decisions, debt | Analyst (read-only) + Context Service | `impact.md` with citations | Every claim cites blueprint/code |
| **S3 Clarify** | Interview the product owner until the readiness criteria are met (not N questions) | Interviewer (grill-style, one question at a time, ranked by risk × uncertainty) | Q&A log → decisions with provenance | Readiness: every AC testable, NFRs numeric, no unresolved blocking question |
| **S4 Contract** | Write the Change Contract: ACs (Given/When/Then), linked invariants, eval obligations, NFR budgets, allowed blast radius, rollback idea | Analyst drafts; **human approves for R1+** | `contract.yaml` (versioned) | Consistency check (Spec Kit's `analyze` idea): ACs ↔ invariants ↔ blueprint, no contradictions |
| **S5 Design** (R2+) | Design note/ADR; threat-model delta (STRIDE per changed data flow + MAESTRO per agentic component); alternatives considered | Architect; Adversary critiques | `design.md`, `adr-*.md`, `threats.delta.yaml`, blueprint delta (planned) | Adversary findings resolved or accepted; R3 human sign-off |
| **S6 Plan** | Task DAG with roles, file scopes, dependencies and test obligations | Planner | `plan.yaml` | Engine validation: acyclic, AC coverage 100%, disjoint parallel scopes, budget fits |
| **S7 Test design** | Independent tests from the contract: **public** tests (visible to the builder, the TDD red bar) and **held-out** tests (vault) across general, negative, boundary, edge, adversarial and regression cases; new eval scenarios | Test Designer(s), different context from Builder; Adversary for adversarial cases | tests on branch; held-out set in vault; scenario specs | Public tests **fail** on the current code for the right reason (red verified); mutation smoke on new tests |
| **S8 Build** | Implement in worktrees against public tests; fast inner loop (unit tests, lint, types) | Builder(s), parallel per DAG | commits on mission branches; `BuilderResult` | Post-mission audit: protected paths, test tampering, deps, secrets, blast radius |
| **S9 Verify** | Full evidence collection on the merged change branch (see `05`): static, unit, held-out, mutation, contract, integration/state, agent evals (T0–T2/T3 by risk), security scans and red-team regression, performance; **independent review** | Eval & Security services (deterministic runners); Verifier (cross-family for R2+) | Evidence bundle | Gate policy per risk class (see `05` §4.8) |
| **S9r Recover** | Classify failure, then a bounded repair strategy (`06`) | Diagnostician → Builder | diagnosis, repair missions | Budget and attempt limits; no-progress detector; escalate |
| **S10 Readiness** | Release Readiness Report: deterministic facts (gates, coverage, control matrix, deltas versus baseline), narrated by the Reporter (who cannot alter verdicts) | Release Reporter + human | `readiness.md` + signed evidence manifest | All gates pass; required approvals recorded; blueprint delta merged and drift-clean |
| **S11 Release** | Merge, tag, changelog, deploy via the `Deployer` port. POC: local staging ports + smoke + replay; production: canary, then progressive rollout with SLO-based auto-rollback | Deployer adapter; human approval for R2+ | release record | Smoke/canary health; rollback rehearsed for R3 |
| **S12 Operate** | Production signals (errors, latency, guardrail blocks, dispositions, eval-on-sampled-traffic) become incidents/work items | Observability adapters | alerts → new `WorkItem`s | SLO burn-rate rules |
| **S13 Learn** | Retrospective; escaped-defect ⇒ regression rule; knowledge candidates | Curator | candidates (`03` §4.4) | Candidate validation is a separate workflow |

### Lifecycle rules that prevent self-approval

1. A role that produced an artifact can never produce the verdict on it. Enforced by the ledger: the mission ID
   of the producer must not equal the reviewer's, and for R2+ the reviewer's model family must differ.
2. Builders cannot read held-out tests or red-team seeds (vault, scoped tokens).
3. Changes to `.forge/evals/**`, `.forge/gates.yaml`, `.forge/policy/**`, CI config, or any *existing* test file
   inside a builder mission ⇒ the mission is voided, or the change is routed to a Verifier who must approve it with
   a justification. Weakening an assertion is detected (AST diff on asserts, thresholds, `skip`/`xfail`).
4. Gates are code in FORGE plus thresholds in the project's `gates.yaml`. Thresholds can only be loosened by a
   human-authored commit, which itself raises an R3 approval.
5. The release requires a human approval for R2+ that is **not** an agent action. In POC that is a CLI/MCP
   confirmation recorded with the operator identity; in production, GitHub protected branches + CODEOWNERS + a
   FORGE required status check.

### Jira / Rovo specifics (production)
- Inbound: a webhook or polling adapter maps an issue to a `WorkItem`; FORGE writes back status, questions (as
  comments), the contract link and the readiness report link. Clarification questions can be answered in Jira and
  are ingested as untrusted text, which needs a human-identity check before it becomes a *decision*.
- Rovo and Atlassian MCP can serve as additional context sources (Confluence pages), always as untrusted L7
  content.
- POC: a local markdown tracker (`.forge/tracker/*.md`) behind the same `Tracker` port. The Atlassian connector in
  this environment needs authorising before it can be used.

### How it looks from Claude Code in VS Code (operator experience) *(illustrative: numbers are made up)*
```
you> /forge intake "Callers should be able to give 3 characters of their memorable word"   (or: forge intake VL-23)
forge> VL-23 triaged: R3 (touches INV-IDV-*, Slot.secret). 4 clarifying questions… (answers inline)
forge> Contract drafted → please approve (forge_approve VL-23 contract)
forge> Plan: 5 tasks, 2 builders, test designer, adversary. Running… (forge_status VL-23)
forge> S9 Verify: held-out 38/38, mutation 81% (baseline 78%), T1 evals pass^5 safety 100%,
       red-team: 0 new findings, Codex review: 2 minor. Readiness report ready → approve release?
```
