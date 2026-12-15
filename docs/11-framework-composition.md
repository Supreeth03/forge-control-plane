# What FORGE Is Built From (Framework Composition)

**Short answer:** FORGE is **its own framework**. It is **not** a combination of HVE Core, Spec Kit, Superpowers
and Grill Me installed side by side. Those four are *methodologies packaged as prompt/skill libraries that run
inside a coding agent*. FORGE **absorbs their best practices** and re-implements them as its own stages, role
definitions and skills. Underneath, it runs on a small set of **boring, replaceable runtime libraries**, each
behind a port.

## Why not mix HVE + Spec Kit + Superpowers + Grill Me directly

| Problem | Detail |
|---|---|
| **They duplicate each other** | HVE (Research→Plan→Implement→Review), Spec Kit (constitution→specify→plan→tasks→implement) and Superpowers (brainstorm→plan→subagent execution→review) are three different versions of the *same* pipeline. Installing all three gives three competing sources of truth |
| **They conflict on artifacts** | Each keeps its own files in its own layout (`.copilot-tracking/`, Spec Kit's spec/plan/tasks files, Superpowers' plan docs). Nothing reconciles them |
| **They all make the coding agent the orchestrator** | Control flow lives in prompts the agent chooses to follow. That contradicts FORGE's core requirement: framework-controlled orchestration, independent of the agent |
| **They enforce by persuasion** | "Never write code before a failing test" is an instruction. A production system needs enforcement: gates, policy checks, diff audits |
| **Vendor coupling** | HVE is Copilot-oriented; Superpowers is Claude-Code-oriented. FORGE must be agent-agnostic |
| **No production capabilities** | None of them provides durable state, an evidence ledger, permissions, eval/red-team harnesses, release gates or knowledge governance. Those are most of what FORGE is |
| **Churn** | Fast-moving community repos (skill counts and commands change between versions). Production foundations must be stable and versioned by us |

## What FORGE takes from each (absorbed, in our own words, not as dependencies)

| Source | Practice FORGE adopts | Where it lives in FORGE | What FORGE adds |
|---|---|---|---|
| **Grill Me** | Interview the human one decision at a time until the plan is unambiguous; persist answers (glossary, ADRs) | Stage **S3 Clarify**; onboarding steps **B6/G2**; `Interviewer` role + `grilling` skill | Questions ranked by risk × uncertainty; explicit *readiness criteria* as the stop condition; answers become blueprint decisions with provenance |
| **Spec Kit** | Specs as first-class artifacts; a project *constitution*; spec→plan→tasks; `/analyze` cross-artifact consistency | **Change Contract** (S4), project `policies/` + `conventions` (≈ constitution), **Plan DAG** (S6), contract consistency gate | Typed contract linked to invariants, eval obligations, risk class and blast radius; consistency checked by code; Spec Kit files can be **imported** as a contract source |
| **HVE Core (RPI)** | Separate research from planning from implementation; research never writes code; hand off through files, not chat; independent plan critique; review reconciles evidence | Stage separation S2→S6→S8→S9; role permissions (Analyst/Architect/Planner are read-only); **file-backed artifacts on the ledger**; Adversary critique in S5 | The separation is *enforced* by permission profiles and the durable engine, not by "clear the chat" |
| **Superpowers** | Strict red-green TDD; fresh subagent per task; two-stage review (spec compliance, then code quality) | **S7 red-bar verification**, S8 builder missions in fresh worktrees, S9 review split into a contract-conformance check and a quality review | Held-out tests, mutation gate, test-tampering detector, cross-family reviewer |
| **τ-bench / τ-voice / EVA** | State-based grading; duplex voice user simulator; turn-taking metrics | Eval kernel state assertions; voice runner | Grounding/action checks close the "do-nothing agent" gap; cost tiers |
| **OWASP / NIST / MAESTRO** | Threat categories, verification requirements, lifecycle practices | Security service; control catalogue; S5 threat-model delta | Each control mapped to an automated check with evidence |

Where these come from *as text* (prompts, skill files), FORGE writes its own versions. Their licences were not
checked in this research pass; verify them before copying any wording verbatim.

## What FORGE actually depends on (the runtime foundation, production-minded)

| Layer | POC | Production | Port |
|---|---|---|---|
| Durable workflow engine | **DBOS Transact** (SQLite) | DBOS on **Postgres**, or **Temporal** | `WorkflowEngine` |
| Data models / schemas | **Pydantic v2** + JSON Schema | Same | — |
| Persistence | SQLite + content-addressed files | **Postgres** + object storage (S3/Blob) | `ArtifactStore`, `Ledger` |
| Tool/agent protocol | **MCP** (official Python SDK / FastMCP) | Same + ACP | — |
| Coding agents | **Claude Agent SDK / Claude Code CLI**, **Codex CLI** | + Copilot coding agent, ACP agents, enterprise API endpoints | `AgentRuntime` |
| Model calls (judges, interviewer) | Anthropic / OpenAI / Azure OpenAI SDKs | Model gateway (LiteLLM proxy / APIM) | `ModelProvider` |
| Code intelligence | tree-sitter, ripgrep, SQLite FTS5 | zoekt/Sourcegraph-class index, pgvector | `Indexer`, `Retriever` |
| Testing / eval | pytest, Hypothesis, mutmut, **own eval kernel**; DeepEval and Inspect AI as adapters | + Foundry evaluations adapter, online eval workers | `TargetAdapter`, `Assertion`, `Judge` |
| Red team / scanning | promptfoo, PyRIT, Semgrep, gitleaks, osv-scanner, syft, ZAP, Schemathesis | + enterprise SAST/DAST | `Scanner`, `RedTeamCampaign` |
| Observability | OpenTelemetry → Phoenix/Langfuse (local) | OTel → Azure Monitor/Grafana | — |
| CLI / API faces | Typer, FastMCP server | + FastAPI web console, Jira/GitHub apps | — |
| SCM / CI / deploy | git; local runner | GitHub App + Actions required checks; ACA/AKS canary | `SCM`, `CI`, `Deployer` |

**Selection rules for production dependencies:** permissively licensed OSS or a first-party vendor SDK; actively
maintained; replaceable behind a port; no dependency may own FORGE's control flow, state or gates.

## How the developer still benefits from these community tools
- **Operator side (optional):** you can keep using Superpowers or Grill Me interactively in your own Claude Code
  session while *talking to* FORGE. They are personal productivity tools, not part of FORGE.
- **Import side:** an existing Spec Kit spec or HVE research file can be ingested as an *untrusted input* to S2/S4.
- **Projection side:** FORGE's own skills use the cross-agent `SKILL.md` format, so they are copied into Claude
  Code, Codex or Copilot layouts at mission start.

## One-line summary
**Methodology:** Grill Me's interviewing + Spec Kit's contracts and constitution + HVE's phase separation +
Superpowers' TDD and two-stage review, **re-implemented and enforced by FORGE**.
**Machinery:** DBOS/Temporal + Postgres + Pydantic + MCP + agent SDKs + OTel + an own eval/security kernel,
**all behind ports**.
