# 4. Context, Memory, Skills & Knowledge Evolution

## 4.1 Context engineering is a compiler, not a search box

Every mission gets a **ContextPack** compiled by the Context Service. Agents also have **just-in-time retrieval
tools** (FORGE MCP: `search_code`, `get_symbol`, `get_blueprint_element`, `get_decision`, `find_tests_for`), so
packs stay small and agents explore on demand, the way Claude Code itself uses grep/glob rather than pre-loading.

### Pack layers (in priority order, each with a token budget)

| Layer | Content | Trust | Typical budget |
|---|---|---|---|
| L1 Mission brief | goal, constraints, deliverable schema, role definition | trusted (FORGE-generated) | 1–2k |
| L2 Contract | ACs, linked invariants, NFR budgets, open decisions | trusted (human-approved) | 1–3k |
| L3 Blueprint slices | elements reachable from touched components (graph walk, depth ≤ 2), `fresh` only | trusted if verified; hypotheses labelled | 2–6k |
| L4 Code context | symbols and files ranked by a hybrid of lexical, symbol-graph and recency/co-change, plus the tests covering them | semi-trusted (repo content) | 5–20k |
| L5 Skills | procedures selected by trigger match against role and task | trusted (promoted packs) | 1–4k |
| L6 Lessons | project lessons relevant to touched components | trusted if promoted | ≤1k |
| L7 External | Jira text, vendor docs, tool output, RAG KB content | **untrusted**: fenced and labelled | as needed |

### Every context item carries provenance

`{source_uri, commit|hash, retrieved_at, producer, trust: trusted|semi|untrusted, freshness, reason_selected}`.
The pack manifest is stored on the ledger, so any agent decision can be traced back to exactly what it saw.

### Context rules

- **Deny by default** for secrets and sensitive data: `.env*`, key and cert files, archives, `recordings/`, `logs/`
  and data stores. The app profile can add rules. These rules apply to retrieval tools *and* to the agent's own
  file reads (enforced in layer 2 permissions plus layer 5 audit).
- **Untrusted content is fenced:** it is wrapped in explicit delimiters with an instruction-hierarchy note, never
  merged into L1/L2, and stripped of invisible Unicode and markdown/HTML that could smuggle instructions. Jira text
  is untrusted even when written by colleagues, because comments and attachments are an injection vector (ASI01).
- **Isolation:** missions never share a context window. Builder and Verifier get *different* packs on purpose:
  the Verifier gets the contract and the diff, but not the builder's reasoning, to avoid anchoring.
- **Invalidation:** a pack is keyed by the hashes of its inputs. If a blueprint element goes stale or a file
  changes, dependent packs are invalidated and resumed missions recompile them.
- **Compaction is FORGE's job, not the model's:** long-running work is split into missions with file-backed
  handoffs (HVE's RPI insight), so no mission relies on a lossy `/compact`.
- **Measure context quality:** each pack gets a post-mission *context utility* record (which items the agent
  actually opened or cited, and what it had to search for). Retrieval ranking is tuned from this data over time,
  so context quality is an evaluated property, not a hope.

### Retrieval implementation (POC → production)
- POC: `ripgrep` + **tree-sitter** symbol/call graph + **SQLite FTS5**, optionally with local embeddings
  (sentence-transformers/fastembed; the reference app already uses all-MiniLM-L6-v2). Hybrid lexical + symbol ranking
  beats pure vectors for code.
- Production: a code-intelligence service (zoekt/Sourcegraph-class index, SCIP), Postgres + pgvector for documents,
  and a shared index per repo with per-tenant ACLs.

## 4.2 Three memory stores, deliberately separate

| Store | Holds | Location | Lifecycle | Who writes |
|---|---|---|---|---|
| **Framework knowledge** | Role definitions, skills, evaluators, policies, templates, security control catalogue, generic lessons | FORGE repo `packs/` (semver, signed releases) | Changed only via PR + review + FORGE meta-benchmark | Humans; Curator proposes candidates |
| **Project knowledge** | Blueprint, ADRs, contracts, glossary, project skills/evaluators, project lessons, eval suites | Project repo `.forge/` | Versioned with code; drift-checked | Missions (as deltas) + humans; promotion-gated |
| **Execution memory** | Workflow state, mission transcripts, context-pack manifests, evidence, verdicts, retrospectives, metrics | FORGE home (`D:\forge-home` POC; Postgres + object store prod) | Retention policy; PII-scrubbed; summarised into candidates | The engine only (append-only ledger) |

Plus one **restricted vault** in FORGE home: held-out tests, red-team seeds, judge calibration labels and
canary tokens. These are readable only by FORGE runners and Verifier/Adversary roles, never by Builders.

**Why separate:** different trust levels, different change control and different lifetimes. Mixing them is how
agent frameworks end up with project-specific hacks in global instructions, or with stale transcripts treated as
truth.

## 4.3 Skills, evaluators and instructions as governed assets

- **Format:** `SKILL.md` with front-matter (`name`, `description/triggers`, `roles`, `version`, `requires_tools`,
  `provenance`, `eval_ref`), the de facto cross-agent format, projected into each runtime at mission start.
- **Every skill has an evaluation.** A skill is promoted only with a linked eval that shows it helps: a set of
  replayable tasks where the skill improves a metric without regressing others. A skill without an eval stays a
  candidate.
- **Evaluators** (deterministic checks, judge rubrics, scenario generators) are versioned the same way.
  **Judge evaluators also need calibration evidence** (agreement with human labels; see `05` §4.5).
- **Instructions** (role prompts, project conventions) are versioned, and their effect is tracked as a pack
  version on every mission.

## 4.4 Knowledge evolution pipeline (controlled self-improvement)

```
Episode (mission/run) ─► Retrospective ─► Candidate ─► Validation ─► Governance ─► Promotion ─► Monitoring
                         (Curator,         (lesson,      (replay on     (human        (versioned,   (effect
                          structured)      skill,        benchmark,     approval;     provenance,   tracking,
                                           evaluator,    regression     two-person    rollback      auto-demote
                                           instruction)  & safety)      for framework) handle)       on harm)
```

- **Triggers:** escaped defects, repeated repair loops, reviewer findings that recur, human corrections, gate
  near-misses, and slow or costly missions.
- **Hard rule: escaped defect ⇒ regression test.** Every bug found after a gate passed must produce (a) a regression
  test/eval case in the project suite and (b) a candidate evaluator or skill in framework knowledge, when the class
  of bug generalises.
- **Validation is empirical:** candidates are replayed against the **FORGE meta-benchmark** (`06` §7.3) and the
  project's suites. Promotion requires improvement on the target metric with no regression on safety metrics. That
  is a deterministic gate, with a human signature on top.
- **Poisoning defences (ASI06):** candidates derived from untrusted content are flagged and cannot auto-promote.
  Each candidate records the episode IDs and inputs it came from. Promoted packs are content-hashed and the
  ledger records who approved them. A *demotion* path (one command, reversible) exists for everything.
- **What can never be a candidate:** gate definitions, policy rules, permission profiles, the risk classifier,
  ledger code, or anything else in the kernel. Those change only through human-authored PRs.
