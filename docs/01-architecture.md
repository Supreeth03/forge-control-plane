# 1. Recommended Architecture & Core Principles · 2. Agent Orchestration

## 1.1 Core design principles

1. **Agents propose; FORGE disposes.** Agents generate designs, code, tests, reviews and attacks. Only
   deterministic gates over objective evidence advance a change. Human approval is required above a risk
   threshold. This is the reference app's thesis ("AI understands; deterministic code decides") applied to
   engineering.
2. **The control plane owns state, policy and evidence; agents own cognition.** Lifecycle control flow is code. No
   LLM decides "what stage comes next". LLMs decide *how* to accomplish a mission and may *request* a re-plan,
   which the engine validates.
3. **Contracts, not conversations.** Every unit of work is a versioned *Change Contract*, and every agent handoff
   is a file-backed artifact. Chat history is never the system of record. (HVE's RPI is right about this, and so
   is Spec Kit.)
4. **Proportional process.** Rigour scales with a computed *risk class* (R0–R3), so a typo fix does not get a
   threat model and an ID&V change cannot skip one. This is how we avoid "rigid, unnecessarily prescriptive
   workflows" without losing safety.
5. **Freedom inside walls.** A mission gets a goal, context, tools and budget, and is free to explore, challenge
   the contract (through a structured `objection` output) and choose its approach. The walls are enforced by
   isolation and policy, never by asking nicely in a prompt.
6. **Separation of duties is structural.** Whoever builds does not write the held-out tests, does not review, and
   cannot edit gates, policies or evaluators. These rules are enforced by protected-path diff checks and scoped
   tokens.
7. **Oracle hierarchy.** Deterministic assertion › system-of-record state › trace/authorization assertion ›
   calibrated LLM judge › human. Critical properties must have an oracle in the first three tiers.
8. **Provenance everywhere.** Every context item, blueprint claim, lesson and verdict carries its source,
   commit/hash, timestamp, producer and trust level.
9. **Ports and adapters for everything replaceable:** workflow engine, storage, models, coding agents, retrieval,
   tracker, SCM, CI, deploy, scanners, judges, audio synthesis. The POC adapters are local and free. Production
   adapters swap in without touching the kernel.
10. **Secure FORGE itself first.** FORGE ingests untrusted text (Jira, repos, RAG docs, tool output) and runs agents
    that execute code. That makes it a high-value target, so it gets its own threat model (`05` §5.2).
11. **Bounded autonomy.** Every loop (repair, re-plan, red-team, learning) has a budget for attempts, tokens, money
    and wall-clock, plus a no-progress detector. Exhaustion escalates to a human. It never silently degrades a gate.
12. **The learning loop cannot touch the kernel.** Gates, policies, the ledger and the permission model change only
    through human-authored, independently reviewed changes.

## 1.2 Logical architecture

```
            OPERATOR FACES                                  INTAKE
  ┌──────────────────────────────┐                ┌──────────────────────┐
  │ forge CLI │ FORGE MCP server  │◄── Claude Code │ Jira/Rovo webhook,   │
  │ (approvals, status, reports)  │    in VS Code, │ GitHub issues, local │
  └──────────────┬───────────────┘    Copilot…    │ markdown tracker     │
                 │                                 └──────────┬───────────┘
═════════════════▼════════════════ FORGE CONTROL PLANE ═══════▼═══════════════════════════
 ┌──────────────────────────────────────────────────────────────────────────────────────┐
 │ LIFECYCLE ENGINE (durable workflows: intake→…→release; WorkflowEngine port: DBOS)    │
 │   risk classifier · stage gates · plan-DAG executor · budget & no-progress guards    │
 └───┬──────────────┬──────────────┬───────────────┬──────────────┬──────────────┬──────┘
     │              │              │               │              │              │
 ┌───▼────┐   ┌─────▼─────┐  ┌─────▼──────┐  ┌─────▼──────┐  ┌────▼─────┐  ┌─────▼──────┐
 │MISSION │   │ CONTEXT   │  │ BLUEPRINT  │  │ EVALUATION │  │ SECURITY │  │ KNOWLEDGE  │
 │RUNTIME │   │ SERVICE   │  │ SERVICE    │  │ SERVICE    │  │ SERVICE  │  │ SERVICE    │
 │workspace│  │index,     │  │schema,     │  │scenarios,  │  │scanners, │  │framework / │
 │policy,  │  │retrieve,  │  │versions,   │  │runners,    │  │red team, │  │project /   │
 │adapters │  │pack,      │  │drift,      │  │assertions, │  │threat    │  │execution   │
 │         │  │provenance │  │render      │  │judges,stats│  │model     │  │memory,     │
 └───┬────┘   └───────────┘  └────────────┘  └────────────┘  └──────────┘  │promotion   │
     │                                                                      └────────────┘
 ┌───▼──────────────────────────────────────────────────────────────────────────────────┐
 │ POLICY ENGINE (deterministic PDP): permission profiles · protected paths · gate rules│
 │ EVIDENCE LEDGER (append-only, hash-chained) · SECRETS BROKER · OBSERVABILITY (OTel)  │
 └──────────────────────────────────────────────────────────────────────────────────────┘
═════════════════│═══════════════════════════════════│══════════════════════════════════
     AGENT RUNTIME PORT                           INTEGRATION PORTS
  ┌──────────────┬──────────────┬─────────┐   ┌──────────┬────────┬────────┬──────────┐
  │ Claude Code  │ Codex CLI    │ Model   │   │ SCM(git/ │ CI     │ Deploy │ Tracker  │
  │ (Agent SDK / │ (codex exec) │ API     │   │ GitHub)  │        │        │ (Jira)   │
  │  claude -p)  │              │(judges) │   └──────────┴────────┴────────┴──────────┘
  │ ACP (later)  │ Copilot(later)│        │
  └──────┬───────┴──────┬───────┴─────────┘
         ▼              ▼
   isolated git worktree per mission  →  MANAGED APP REPO (+ .forge/ app profile & blueprint)
```

### The services in one line each
- **Lifecycle engine:** durable stage machine per work item. It executes plan DAGs, enforces budgets, and calls
  gates. It contains no LLM.
- **Mission runtime:** prepares the workspace (worktree), compiles the permission profile, invokes an
  `AgentRuntime` adapter, streams events, collects the structured deliverable, then runs post-mission checks.
- **Context service:** indexes repos and documents, retrieves with provenance, applies deny rules, compiles
  *context packs* and serves just-in-time retrieval tools over MCP.
- **Blueprint service:** the versioned System Blueprint (schema, store, drift detection, rendering, diffing).
- **Evaluation service:** scenario specs, target adapters, runners (tiers T0–T4), assertion library, judge
  calibration, statistics and verdicts.
- **Security service:** scanner adapters, red-team campaign adapters, threat-model deltas, control-coverage
  matrix.
- **Knowledge service:** the three memory stores, the candidate→promotion pipeline and skill/evaluator registries.
- **Policy engine:** pure functions from (actor, action, resource, context) to allow/deny/needs-approval, plus gate
  rules evaluated over evidence.
- **Evidence ledger:** an append-only record of missions, artifacts (by hash), runs, verdicts and approvals.
  Hash-chained so that tampering is detectable.
- **Secrets broker:** holds credentials (Azure keys, tokens). It hands them to *FORGE-owned* runners such as the
  eval service, and **never to coding agents**.

## 1.3 Key domain objects (the shared vocabulary)

| Object | What it is | Lives in |
|---|---|---|
| `WorkItem` | Normalised intake (Jira story, idea, bug, incident). Its text is **untrusted** | FORGE store; mirrored to the tracker |
| `ChangeContract` | Acceptance criteria (Given/When/Then), linked blueprint elements and invariants, eval obligations, NFR budgets, risk class, allowed blast radius (paths/components), open decisions | Project repo `.forge/contracts/` (versioned) |
| `Plan` | A validated DAG of `Task`s (role, inputs, expected outputs, files in scope, dependencies) | FORGE store + contract folder |
| `Mission` | One agent invocation: role, brief, context pack, permission profile, budget, deliverable schema | Ledger |
| `ContextPack` | Compiled, provenance-tagged context for a mission | Ledger (by hash) |
| `Evidence` | A test run, eval result, scan or review: typed, hashed, linked to commit and contract | Ledger + artifact store |
| `Verdict` | A gate decision: pass, fail or needs-approval, with the evidence it consumed | Ledger |
| `Blueprint` | The versioned system model (see `02`) | Project repo `.forge/blueprint/` |
| `Candidate` | A proposed lesson, skill, evaluator or instruction awaiting validation and promotion | Knowledge store |

## 1.4 Risk classes (drive the depth of process)

The risk classifier is deterministic and runs first. An LLM may *argue* a class upward but never downward. It
computes the class from the blueprint elements a change touches:

| Class | Example triggers (the reference app) | Mandatory extras over R0 |
|---|---|---|
| **R0** trivial | Docs, copy in UI, comments | Static checks + existing tests |
| **R1** normal | New normaliser format, UI component, prompt wording that touches no rules | + contract, TDD, held-out tests, same-family independent review |
| **R2** sensitive | Journey/SOP logic, tool schemas, guardrail tuning, VAD settings, RAG content | + design note, T1/T2 evals, **cross-family review**, security regression suite |
| **R3** critical | ID&V, PII handling, MCP scopes/authorization, transfer consent, secrets, auth, payment/refund | + threat-model delta, full red-team campaign, T3 voice matrix, **human approval required**, two independent reviews |

Elements carry a `criticality` field in the blueprint (`02` §3.1). Classification is the max over touched
elements, plus rules such as "adds a dependency ⇒ ≥R1" and "touches `.forge/` gates or policy ⇒ R3 and a
human-authored change only".

---

# 2. How FORGE Independently Orchestrates Coding Agents & Subagents

## 2.1 Resolving the central tension

You want to *use FORGE from Claude Code in VS Code* **and** you want FORGE to orchestrate agents
*independently of whichever coding agent is used*. If FORGE were a Claude Code plugin (skills, hooks,
subagents), Claude Code would be the orchestrator, and FORGE would be coupled to it and to its context window.

**Resolution: two distinct planes.**

- **Operator plane:** you talk to Claude Code (or Copilot, Codex or the CLI). Claude Code talks to FORGE through
  FORGE's **MCP server**, using tools like `forge_intake`, `forge_status`, `forge_answer_question`,
  `forge_approve`, `forge_report` and `forge_search_blueprint`. A thin optional Claude Code plugin adds slash
  commands and a status line. It is an adapter, not the brain.
- **Worker plane:** FORGE launches **its own** agent processes for missions: headless Claude Code (Agent SDK /
  `claude -p --output-format stream-json`) and `codex exec --json`. Each runs in a fresh git worktree with a
  compiled permission profile, and neither process shares context with your interactive session.

**Consequence to accept:** recursion (Claude Code → FORGE → headless Claude Code). That is fine technically, but
it multiplies usage. The reported June 2026 change makes subscription `claude -p`/SDK usage draw on a separate
credit (unverified). FORGE therefore has a **budget governor** per work item and a global concurrency limit
(POC default: 1–2 concurrent missions).

## 2.2 The `AgentRuntime` port

```python
class RuntimeCaps(BaseModel):
    model_family: str                 # "anthropic", "openai", ... used for independence rules
    edits_files: bool
    structured_output: bool           # can return JSON matching a schema
    native_permissions: bool          # tool allow/deny rules, permission modes
    native_sandbox: Literal["none", "workspace", "os"]
    mcp_client: bool                  # can consume FORGE's scoped MCP tools
    subagents: bool                   # can fan out internally
    hooks: bool                       # pre/post tool interception (Claude Agent SDK can_use_tool / hooks)

class AgentRuntime(Protocol):
    name: str
    caps: RuntimeCaps
    async def run(self, mission: Mission, ws: Workspace, policy: CompiledPolicy,
                  on_event: Callable[[AgentEvent], Awaitable[None]]) -> MissionResult: ...
    async def cancel(self, mission_id: str) -> None: ...
```

**POC adapters:**

| Adapter | Invocation | Enforcement used | Typical roles |
|---|---|---|---|
| `claude_sdk` (preferred) | Claude Agent SDK (Python), using the CLI's auth | `allowed_tools` / `disallowed_tools`, permission mode, **`can_use_tool` callback routed to the FORGE policy engine** (every tool call is a policy decision), hooks for audit, `mcp_servers` = FORGE scoped gateway, `cwd` = worktree | Builder, Planner, Architect, Diagnostician |
| `claude_cli` (fallback) | `claude -p --output-format stream-json --permission-mode … --allowedTools … --mcp-config … --append-system-prompt …` | CLI flags + settings file generated per mission | Same |
| `codex_cli` | `codex exec --json --sandbox read-only` (reviewer) / `workspace-write` (builder) | Codex sandbox modes, no network | **Independent Verifier/Reviewer** (cross-family), alternative Builder |
| `model_api` | Direct LLM call via the `ModelProvider` port (Anthropic, OpenAI, Azure OpenAI, Ollama) | No tools, or FORGE-defined tools only | Interviewer, judges, Curator, report writer, scenario/persona simulators |
| `acp` (Phase 8+) | Agent Client Protocol over stdio | Per agent | Any ACP agent (Gemini CLI natively; Claude and Codex via adapters) |

Adding Copilot later is a new adapter (GitHub Copilot coding agent via the GitHub API, or the Copilot CLI). Nothing
else changes.

## 2.3 Missions: freedom inside walls

A mission brief is the only prompt an agent receives from FORGE. It is generated, versioned and stored by hash.

```yaml
mission: M-0142
role: builder                  # from packs/core/roles/builder.md (versioned role definition)
work_item: VL-23  contract: .forge/contracts/VL-23/contract.yaml@a1b2c3
goal: >
  Implement partial-character memorable-word verification (SOP flag 9) so the caller is asked
  for 3 characters at random positions instead of the full word.
you_may:
  - explore the repository and run the fast test loop (pytest -q tests/, ruff)
  - challenge the contract: return `objections[]` if an AC is ambiguous, unsafe or contradicts the blueprint
  - propose blueprint deltas
you_must_not:                  # informational; enforcement is in policy, not here
  - modify tests outside tests/ you created in this mission, .forge/**, CI or policy files
  - read .env*, *.zip, recordings/**, logs/**
context_pack: cp-7f3e…  (blueprint slices: idv journey, Slot.secret semantics, guardrail no_secret_repeated;
                         code: journeys/idv.py, journeys/dsl.py, normalizers.py; lessons: 2)
tools: [fs(worktree), shell(allowlist: pytest, ruff, python -m), forge_mcp: search_code, get_blueprint, ask_question]
budget: {max_turns: 60, max_usd: 3.00, wall_clock_min: 40}
deliverable_schema: BuilderResult  # files_changed, tests_added, ac_coverage map, objections, blueprint_delta, notes
```

**Enforcement layers (defence in depth). Each assumes the others can fail:**

1. **Workspace isolation:** one git worktree per mission, on a mission branch. The agent never touches `main`, and
   the worktree has no `.env` (the profile declares required env var *names* only).
2. **Runtime-native permissions:** tool allow/deny lists, shell command allowlists, and Codex sandbox modes. For
   Claude via the SDK, *every* tool call goes through `can_use_tool` → FORGE's policy engine, then allow, deny or
   ask.
3. **Scoped FORGE MCP gateway:** agents reach FORGE services only through an MCP endpoint whose URL/token is
   scoped per mission and role (the same least-privilege-by-URL pattern the reference app uses for its MCP scopes). A
   builder has no `approve` tool and no `heldout` tool.
4. **OS sandbox (when available):** with Docker or WSL2, missions run in a container with egress limited to the
   package registry (and the model API). Without it, layers 1–3 and 5 remain, and the README states that this is
   weaker.
5. **Post-mission verification (cannot be bypassed by the agent):** a deterministic diff audit against
   protected paths, test-tampering detection (deleted/weakened assertions, added `skip`/`xfail`, loosened
   thresholds), dependency additions, secret patterns and blast-radius limits. A violation voids the mission.
   It is never auto-merged.

## 2.4 Dynamic teams without a "manager LLM"

- The **Planner** mission outputs a `Plan` as data: a DAG of tasks with roles, files in scope and dependencies.
- The **engine validates** it before execution: schema, acyclic, every AC covered by at least one task and one
  test obligation, parallel builder tasks have disjoint file scopes, and the total budget fits.
- The engine **instantiates the team**: N builders in parallel on independent nodes, a Test Designer per
  component, an Adversary if the risk class is R2+, and a Verifier after merge of the task branches. A different
  runtime can be assigned per role (policy: `verifier.model_family != builder.model_family` for R2+).
- **Re-planning** is an agent *request*. A mission returns `objections` or `replan_request`, and the engine
  decides: it is allowed within budget, otherwise escalated. This gives agents room to be creative and challenge
  the plan without giving them control flow.
- **Inter-agent communication** goes only through artifacts on the ledger, never agent-to-agent chat. This
  defeats insecure inter-agent messaging (ASI07) by construction, and every handoff is inspectable.

## 2.5 Role catalogue (versioned role definitions in packs)

| Role | Runtime (POC default) | Sees | Can write | Never |
|---|---|---|---|---|
| Analyst / Interviewer | model_api (Claude) | Work item, blueprint, code (read-only) | Questions, clarified contract draft | Code |
| Architect | claude_sdk (read-only tools) | Blueprint, code | Design note, ADR, blueprint delta, threat-model delta | Code |
| Planner | claude_sdk (read-only) | Contract, blueprint, code | Plan DAG | Code |
| Test Designer | claude_sdk | Contract, interfaces (not implementation diff) | Public tests; **held-out tests to FORGE vault** | Production code |
| Builder | claude_sdk or codex_cli | Contract, context pack, public tests | Production code, own new tests | Held-out tests, `.forge/`, gates, CI |
| Verifier / Reviewer | **codex_cli** (cross-family) read-only | Contract, diff, evidence | Structured review | Any file |
| Adversary | model_api + PyRIT/promptfoo | Contract, threat model, running app | Attack cases and findings | Code |
| Diagnostician | claude_sdk (read-only + run tests) | Failure evidence, logs | Diagnosis + repair brief | Code |
| Curator | model_api | Run ledger, retrospectives | Knowledge *candidates* | Promoted knowledge |
| Release Reporter | model_api | Ledger evidence | Readiness report (narrative over deterministic facts) | Verdicts |

Role definitions are markdown with YAML front-matter (like Claude Code agents and HVE agents), but **runtime-neutral**.
Adapters translate them (Claude: system prompt + tools; Codex: `AGENTS.md`-style instructions + sandbox).

## 2.6 Using native subagents and skills without depending on them

When a runtime supports internal subagents or skills (Claude Code does), a mission *may* use them for
exploration. FORGE treats the mission as a black box with a typed deliverable and post-hoc verification. FORGE
skills are authored once in a neutral format (`SKILL.md` + front-matter, a de facto standard across Claude Code,
Copilot and Codex) and **projected** into each runtime's layout at mission start (for example by copying into the
worktree's `.claude/skills/` or the equivalent), so no skill is written twice.
