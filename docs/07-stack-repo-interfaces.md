# 8. Technology Stack (POC vs Production) · 9. Repository Structure & Extension Interfaces

## 8.1 POC stack (personal Windows 11 machine, primarily free/OSS)

| Concern | POC choice | Status on this machine | Production replacement (same port) |
|---|---|---|---|
| Language/runtime | **Python 3.12** (FORGE core); Node 24 for promptfoo/TS tooling | ✅ present | Same |
| Packaging | **uv** (lockfile, fast venvs) | ❌ install (`pip install uv` or winget) | Same + private index |
| CLI / MCP face | Typer CLI; **FastMCP** server (the reference app already uses FastMCP 4) | pip | Same + web console + Jira/GitHub apps |
| Schemas | Pydantic v2 + JSON Schema export | pip | Same |
| Workflow engine | **DBOS Transact + SQLite** (verified: crash-resume on this machine) | pip (needs `--use-feature=truststore` behind Avast) | DBOS + Postgres, or **Temporal** (cluster/Cloud) for multi-service fleets |
| State/artifact store | SQLite (index) + filesystem content-addressed store under `D:\forge-home` | — | Postgres + S3/Azure Blob (immutable, versioned) |
| Ledger | Append-only SQLite table, SHA-256 hash chain, periodic signed checkpoints | — | Postgres + WORM storage / transparency log; signing via KMS |
| SCM | **git** worktrees, local branches | ✅ git; the reference app needs `git init` | GitHub (App, protected branches, CODEOWNERS, required checks) |
| Coding agents | **Claude Agent SDK / Claude Code CLI**; **Codex CLI** (`codex exec`) | ✅ claude; ❌ codex (`npm i -g @openai/codex`) | + Copilot coding agent, ACP agents, Claude/Codex via API keys under enterprise terms |
| Model access (judges, interviewer) | `ModelProvider` port: Anthropic (via your plan/API), OpenAI, Azure OpenAI; optional **Ollama** for cheap local summarisation | ❌ Ollama optional | Model gateway (LiteLLM proxy / Azure APIM AI gateway) with quotas, logging, residency |
| Retrieval | ripgrep, **tree-sitter**, SQLite FTS5, optional sentence-transformers | pip/winget | zoekt/Sourcegraph-class code search, pgvector |
| Sandbox | **Docker Desktop (WSL2)** recommended; fallback = worktree + permission profiles + no-secrets env | ❌ not installed | Ephemeral containers/microVMs (gVisor/Firecracker), devcontainers, egress policy |
| Secrets | Windows Credential Manager via `keyring`; app `.env` read **only** by FORGE runners | — | Azure Key Vault / HashiCorp Vault, workload identity (Entra) |
| Eval | FORGE eval kernel + pytest + Hypothesis + mutmut; DeepEval optional; Inspect AI for the meta-benchmark | pip | + Foundry evaluations adapter, online eval workers |
| Voice eval | Azure TTS (existing resource) + **a local TTS** (local) + SAPI; numpy/soundfile/scipy augmentation; MUSAN/DEMAND noise; jiwer | pip + corpora download | + real recording corpus, telephony test numbers (ACS/Genesys) |
| Security | gitleaks, **Semgrep CE**, Bandit, osv-scanner, pip-audit, npm audit, syft, Schemathesis, OWASP ZAP (Java 17 ✅), **promptfoo**, **PyRIT** | downloads | + enterprise SAST/DAST, CSPM, Defender for AI / Foundry red-teaming agent |
| Observability | OpenTelemetry SDK (GenAI semantic conventions, still in "Development") → **Arize Phoenix** local (OSS) or Langfuse self-host; JSONL fallback | pip | OTel collector → Azure Monitor / Grafana stack; Langfuse/Phoenix server |
| Reports | Markdown + static HTML (readiness report, eval dashboards) | — | Published to Confluence/GitHub Pages/portal |
| Tracker | Local markdown tracker | — | Jira/Rovo (webhooks + Atlassian MCP) |
| CI | Local `forge verify` runner; generated GitHub Actions workflow (inactive until a remote exists) | — | GitHub Actions/Azure DevOps with FORGE gate as a required status check |
| Deploy | `LocalDeployer`: staging ports (e.g. 9000/9100/9200), smoke + shadow replay, tag-based rollback | — | Azure Container Apps/AKS + Argo Rollouts/Flagger canary, OpenFeature flags, SLO-based auto-rollback |

**Windows realities to design for:** path lengths and backslashes (use `pathlib` everywhere); no `fork`
(DBOS and asyncio are fine); Avast HTTPS interception (truststore); PowerShell vs bash scripts (FORGE invokes
commands from the app profile, never hard-coded shells); long-lived processes (FORGE as a user-level background
service, optional).

## 8.2 Why not Temporal or LangGraph for the POC?

- **Temporal:** excellent for production (event-history replay, multi-language workers, visibility UI). Its dev
  server is a single binary (`temporal server start-dev`), so it *is* feasible locally. But the Python SDK's
  determinism sandbox and the separate server process add friction to a one-person POC. Keep it as the documented
  production option behind `WorkflowEngine`.
- **LangGraph:** good for an agent's *internal* reasoning graph, but its checkpoints are not durable execution of a
  multi-day, multi-process engineering workflow. A mission adapter may use LangGraph internally; the backbone
  should not.
- **Azure Durable Functions:** solid in Azure, but it couples the core to a cloud host. A future adapter, if the
  enterprise standard requires it.

## 9.1 Repository layout: FORGE

```
forge/                                  # D:\Dev-Framework (git repo)
├─ pyproject.toml  uv.lock  README.md  LICENSE
├─ docs/                                # this architecture set, ADRs for FORGE itself
├─ src/forge/
│  ├─ kernel/            # domain models: WorkItem, ChangeContract, Plan, Mission, ContextPack, Evidence,
│  │                     #   Verdict, Blueprint schemas, RiskClass; pure, no I/O
│  ├─ engine/            # lifecycle workflows (stages S0–S13), plan-DAG executor, budgets, no-progress guard
│  │  └─ backends/       #   WorkflowEngine port: dbos_engine.py (POC), temporal_engine.py (later)
│  ├─ policy/            # PDP: permission profiles, protected paths, risk classifier, gate evaluator
│  ├─ ledger/            # append-only evidence store, hash chain, verification CLI
│  ├─ missions/          # workspace (worktrees), mission compiler (brief + policy), post-mission audit
│  ├─ runtimes/          # AgentRuntime port + claude_sdk.py, claude_cli.py, codex_cli.py, model_api.py, acp.py
│  ├─ models/            # ModelProvider port + anthropic, openai, azure_openai, ollama
│  ├─ context/           # indexer (tree-sitter, FTS5), retriever, deny rules, pack compiler, provenance
│  ├─ blueprint/         # schema, store, extractors (deterministic), drift detector, renderer, differ
│  ├─ knowledge/         # three stores, candidate pipeline, pack registry, promotion/demotion
│  ├─ evals/
│  │  ├─ kernel/         # scenario spec, trace model, assertion library, runners, tiers, budgets
│  │  ├─ stats/          # pass^k, Wilson, bootstrap, baselines, flake quarantine
│  │  ├─ judges/         # rubric runner, calibration, agreement metrics
│  │  ├─ voice/          # AudioSynth/Augmenter ports, duplex simulator, voice metrics
│  │  └─ adapters/       # deepeval, inspect, foundry (later)
│  ├─ security/          # scanner adapters, red-team adapters (promptfoo, pyrit), canaries, threat model,
│  │                     #   control catalogue + coverage matrix
│  ├─ integrations/      # Tracker (local, jira), SCM (git, github), CI (local, gha), Deployer (local, aca),
│  │                     #   Notifier/Approver (cli, mcp, web)
│  ├─ secrets/           # SecretsBroker port: keyring (POC), keyvault (prod)
│  ├─ observability/     # OTel setup, GenAI span helpers, cost accounting
│  └─ faces/             # cli.py (Typer), mcp_server.py (FastMCP), web/ (later)
├─ packs/                              # FRAMEWORK KNOWLEDGE (versioned, hashed, signed)
│  ├─ core/   roles/*.md  skills/*/SKILL.md  templates/  policies/default.yaml  gates/default.yaml
│  ├─ security/  controls/catalogue.yaml  attacks/  semgrep-rules/
│  ├─ evals/  techniques/ (boundary, negative, metamorphic…)  rubrics/  universal/
│  └─ voice/  matrices/ (accents_core, snr_core, channels)  metrics.yaml
├─ benchmarks/                         # FORGE meta-benchmark (seeded tasks, Inspect tasks)
├─ plugins/claude-code/                # thin operator plugin: slash commands → FORGE MCP (optional)
└─ tests/                              # FORGE's own tests (unit, contract, workflow crash/resume, policy)
```

### In each managed project (the reference app)
```
.forge/
├─ project.yaml          # APP PROFILE: install/start/stop/health/reset commands per OS, services & ports,
│                        #   target adapter, event adapter, env var NAMES + secret refs, deny rules, budgets
├─ blueprint/            # *.yaml elements + rendered views
├─ decisions/            # ADRs (incl. imported SOP flags)
├─ contracts/<item>/     # contract.yaml, impact.md, plan.yaml, design.md, readiness.md
├─ evals/                # scenarios/*.yaml (imported from scripts/scenarios.py), suites.yaml
├─ gates.yaml            # thresholds (protected path)
├─ policy/               # project additions to permission profiles (protected path)
├─ knowledge/            # glossary.md, lessons/*.md (promoted)
├─ skills/               # project skills (promoted)
└─ adapters/             # refapp_target.py, refapp_events.py (app-specific code lives HERE, not in FORGE)
```
**Not in the project repo:** held-out tests, red-team seeds, calibration labels, canaries, execution memory.
These live in `D:\forge-home\vault\<project>\` and `D:\forge-home\runs\`.

## 9.2 Extension interfaces (the ports)

```python
# Orchestration
class WorkflowEngine(Protocol):
    def workflow(self, name: str, version: str) -> Callable: ...          # decorator
    def step(self, *, idempotency_key: str | None = None) -> Callable: ...
    async def start(self, name: str, wf_id: str, **kw) -> Handle: ...
    async def signal(self, wf_id: str, event: str, payload: dict) -> None: ...  # approvals, answers
    async def status(self, wf_id: str) -> WorkflowStatus: ...

# Agents & models
class AgentRuntime(Protocol): ...            # see 01-architecture.md §2.2
class ModelProvider(Protocol):
    family: str
    async def complete(self, messages: list[Msg], *, schema: type[BaseModel] | None = None,
                       tools: list[ToolSpec] | None = None, budget: Budget) -> ModelResult: ...

# Context & knowledge
class Indexer(Protocol):   async def index(self, repo: RepoRef, commit: str) -> IndexStats: ...
class Retriever(Protocol): async def search(self, q: Query, scope: Scope) -> list[ContextItem]: ...
class KnowledgeStore(Protocol):
    async def propose(self, c: Candidate) -> str: ...
    async def promote(self, cid: str, approval: Approval) -> AssetVersion: ...
    async def demote(self, asset: str, reason: str) -> None: ...

# Evaluation
class TargetAdapter(Protocol):               # app-specific, lives in .forge/adapters/
    async def reset_state(self) -> None: ...
    async def snapshot_state(self) -> StateSnapshot: ...
    async def start_session(self, setup: SessionSetup) -> Session: ...
    async def send_text(self, s: Session, text: str) -> None: ...
    async def send_audio(self, s: Session, pcm: bytes, rate: int) -> None: ...
    def events(self, s: Session) -> AsyncIterator[TraceEvent]: ...
    async def end(self, s: Session) -> None: ...
class Assertion(Protocol):
    kind: Literal["trace", "state", "dialogue", "latency", "judge"]
    def evaluate(self, run: RunRecord) -> AssertionResult: ...
class Judge(Protocol):
    async def grade(self, rubric: Rubric, run: RunRecord) -> JudgeResult: ...   # carries calibration id
class AudioSynth(Protocol):  async def speak(self, text: str, voice: VoiceSpec) -> Audio: ...
class Augmenter(Protocol):   def apply(self, audio: Audio, cond: AcousticCondition) -> Audio: ...

# Security
class Scanner(Protocol):
    name: str
    async def scan(self, ws: Workspace, scope: ScanScope) -> list[Finding]: ...
class RedTeamCampaign(Protocol):
    async def run(self, target: TargetAdapter, plan: AttackPlan, budget: Budget) -> list[Finding]: ...

# Integrations
class Tracker(Protocol):   ...   # fetch/normalise items, comment, transition, link
class SCM(Protocol):       ...   # worktree, branch, commit, diff, merge, tag, PR
class CI(Protocol):        ...   # trigger, status, publish check
class Deployer(Protocol):  ...   # deploy(env, artifact) / promote / rollback / health
class Approver(Protocol):  ...   # request(approval) → signed decision with identity
class SecretsBroker(Protocol):
    def lease(self, ref: str, *, for_runner: str, ttl_s: int) -> Secret: ...     # never to agent runtimes
```

**Pack manifest:** every pack declares `name`, `version`, `kind` (`roles|skills|evaluators|policies|controls|matrices`),
`requires` (FORGE version, tools), `content_hash` and `signature`. Packs are the extensibility unit for skills,
hooks (as policy rules or event subscribers), evaluators and integrations.

**Hooks:** FORGE emits lifecycle events (`stage.entered`, `mission.tool_call`, `gate.evaluated`, `verdict.issued`).
Subscribers may observe or add evidence. Only the policy engine may *block*, so extension code cannot silently
override a gate.
