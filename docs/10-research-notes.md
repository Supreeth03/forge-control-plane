# Research Notes: Comparisons & Sources

Research date: 21 Nov 2026. Items marked **(unverified)** came from secondary or conflicting sources.

## A. Engineering-process frameworks

| Framework | Core idea | What FORGE adopts | What FORGE rejects / improves | Overlap / incompatibility |
|---|---|---|---|---|
| **Microsoft HVE Core** (RPI: Research → Plan → Implement → Review) | Constrain the AI by phase: the research agent never writes code; phases hand off through dated files in `.copilot-tracking/`; clear chat between phases; ~49 agents / 11 skills (counts vary between pages) | Phase separation; **file-based handoffs instead of chat memory**; evidence-based planning; independent plan critique | It is a prompt/agent library executed *by* Copilot (Copilot is the orchestrator); no durable state, no deterministic gates, no structural separation of duties; a large agent catalogue increases surface without measurable value | Duplicates Spec Kit's spec→plan→tasks; both assume the coding agent drives |
| **GitHub Spec Kit** (spec-driven development) | `specify` CLI; constitution → spec → plan → tasks → implement; `/analyze` consistency check; multi-agent support; large extension ecosystem | Specs as first-class artifacts; the constitution concept (≈ project policies and conventions); the cross-artifact consistency check | Specs are markdown for humans and agents, not typed contracts linked to invariants and gates; no eval/security depth | Overlaps HVE; compatible as an *import source* for contracts |
| **Superpowers** (obra) | Skills library for Claude Code: brainstorming → approved spec and plan; strict TDD (deletes code written before tests); subagent-driven development with two-stage review (spec compliance, then code quality) | The TDD discipline, red-bar verification, and two-stage review (spec conformance vs quality) | Same-model, same-session review; enforcement by prompt; Claude-Code-specific | Overlaps HVE's review phase |
| **Grill Me / grilling** (Matt Pocock) | The AI interviews you one decision at a time until the plan is unambiguous; `grill-with-docs` persists to glossary and ADRs | The Interviewer role: one question at a time, ranked by risk × uncertainty, stopping on readiness criteria, answers persisted as decisions with provenance | Stateless chat interview → FORGE persists into the blueprint/contract | Complements all of the above |

**Synthesis:** all four put the coding agent in charge and enforce discipline through prompts. FORGE keeps their
best behavioural ideas (phase separation, specs, TDD, interviewing) and moves **authority** into a control plane
with durable state, deterministic gates and structural independence.

## B. Orchestration options

| Option | Durable execution | Ops weight (local) | Fit |
|---|---|---|---|
| **DBOS Transact** | Yes: checkpoints workflows and steps to SQLite/Postgres; in-process. **Verified here:** crash/resume on Windows with v3.6.0 | Lowest (library) | **POC backbone** |
| **Temporal** | Yes: event-history replay; multi-language; visibility UI; LangGraph plugin exists | Medium (dev server binary; determinism constraints) | **Production option** |
| **LangGraph** | Checkpointing, not durable execution (a run lives in one process) | Low | Inside missions only |
| **Azure Durable Functions** | Yes | Cloud-coupled | Enterprise adapter if mandated |
| Restate / Inngest | Yes | Low–medium | Viable alternatives behind the same port |

## C. Coding-agent interfaces

| Agent | Headless interface | Enforcement hooks | Notes |
|---|---|---|---|
| **Claude Code** | `claude -p --output-format json|stream-json`; **Claude Agent SDK** (Python/TS); `--bare` skips auto-discovery | Allowed/disallowed tools, permission modes, **`can_use_tool` callback**, hooks, MCP config | Reported: from 15 Jun 2026, subscription `-p`/SDK usage draws from a separate monthly credit **(unverified)** |
| **Codex CLI** | `codex exec` (`--json`), sandbox `read-only` / `workspace-write` / `danger-full-access` | Sandbox modes, network off by default in workspace-write | CLI appears included on ChatGPT Go; Codex Cloud is not **(Go limits unverified)** |
| **GitHub Copilot** | Copilot coding agent (GitHub-hosted), Copilot CLI | Repository rulesets, environments | Future adapter; FORGE must not depend on it |
| **ACP** (Agent Client Protocol, Zed) | JSON-RPC over stdio; Gemini CLI native; Claude and Codex via open adapters | Per agent | Good long-term universal adapter |

## D. Evaluation tooling

| Tool | Strength | Role in FORGE |
|---|---|---|
| DeepEval | pytest-native; agent metrics (task completion, tool correctness, argument correctness, plan quality), multi-turn (knowledge retention, conversation completeness), conversation simulator | Optional metric library for E5 |
| Microsoft Foundry evaluations | Agent evaluators (intent resolution, tool call accuracy, task adherence, task completion, tool selection…), AI red-teaming agent (wraps PyRIT); GPT-judge based; some preview | Enterprise adapter |
| Inspect AI (UK AISI) | Tasks/solvers/scorers; sandboxing toolkit (Docker Compose); 200+ evals | Meta-benchmark harness |
| τ-bench / τ²-bench / τ-voice (Sierra) | Grading by final database state; dual-control; duplex voice user simulator with interrupt/yield/backchannel policy | Methods (state oracles, duplex sim); note the "do-nothing agent" grading gap → FORGE adds grounding/action checks |
| EVA-Bench (ServiceNow) | Open voice-agent eval; turn-taking (interrupting vs excessive silence); audio-native simulator | Methods for turn-taking metrics |
| LangWatch Scenario | Apache-2.0 agent/voice simulations with noise/interruption | Optional |
| OpenAI realtime eval cookbook | Simulated caller decides wait/respond/acknowledge/interrupt | Method reference |

## E. Red teaming

| Tool | Best at | Role |
|---|---|---|
| **promptfoo** | CI-friendly YAML red-team plugins and strategies (Crescendo, TAP, Best-of-N…); reported acquisition by OpenAI (Mar 2026) **(unverified)** | CI regression red team |
| **PyRIT** (microsoft/PyRIT) | Composable campaigns: targets, attacks, converters, scorers; multi-turn; used by Microsoft's AI Red Team; scorer-evaluation features (2026) | Deep campaigns on R3; custom WS target |
| **garak** | Broad model-level vulnerability scanning | Only if self-hosted models are introduced |
| **mcp-scan** | Tool poisoning, rug-pull detection via description hashing, toxic flows; recent versions scan skills | Pattern for FORGE's MCP/pack pinning |

## F. Standards

- OWASP **Top 10 for Agentic Applications 2026** (published 9 Dec 2025): ASI01 Agent Goal Hijack, ASI02 Tool
  Misuse & Exploitation, ASI03 Identity & Privilege Abuse, ASI04 Agentic Supply Chain, ASI05 Unexpected Code
  Execution, ASI06 Memory & Context Poisoning, ASI07 Insecure Inter-Agent Communication, ASI08 Cascading
  Failures, ASI09 Human-Agent Trust Exploitation, ASI10 Rogue Agents. Guiding principle: *least agency*. (ASI05–10
  names from vendor summaries; **verify wording**.)
- OWASP **AISVS** 1.0 stable; 1.01 in development **(version/chapter count: verify)**.
- OWASP **ASVS 5.0**; OWASP **Top 10 for LLM Applications 2025**; OWASP **AI Testing Guide**.
- NIST **SSDF SP 800-218** + **SP 800-218A** (AI model development community profile).
- NIST **AI RMF 1.0** + **AI 600-1 GenAI Profile** (12 or 13 risks depending on source; **verify**; 400+ actions).
- CSA **MAESTRO** (7-layer agentic threat modelling) + CSA/OWASP Agentic AI Red Teaming Guide; MITRE **ATLAS**.
- OpenTelemetry **GenAI semantic conventions** (agent spans; still "Development"; moved to a separate repo in 2026);
  Phoenix ≥ 15.10 converts GenAI attributes to OpenInference; Langfuse accepts OTLP/HTTP.

## G. Context engineering

Anthropic, "Effective context engineering for AI agents": context as a finite resource; just-in-time retrieval over
pre-loading (Claude Code: CLAUDE.md up front, grep/glob on demand); compaction; sub-agents with clean contexts
returning condensed summaries. Counterpoint (Cognition): sub-agents without shared context make conflicting
assumptions. FORGE's answer: *shared truth through the blueprint and contract artifacts, isolated working
contexts per mission.*

## H. Production CI/CD, approvals, canary, rollback, monitoring

| Concern | Options | FORGE recommendation |
|---|---|---|
| Human approval at deploy | **GitHub environments**: required reviewers (≤ 6 users/teams, one approval suffices), **"prevent self-review"**, wait timers, branch restrictions, *disallow admin bypass*; **custom deployment protection rules** = a GitHub App receiving a `deployment_protection_rule` webhook (≤ 6 rules per environment). Plan caveats: environments on private repos need Pro/Team/Enterprise; custom rules on private repos need Enterprise | FORGE publishes its gate verdicts as a **required status check** on PRs (branch protection + CODEOWNERS for `.forge/gates.yaml` and `.forge/policy/`), and, where available, as a **custom deployment protection rule** so deploys cannot proceed without a FORGE readiness verdict. Human approval through environment reviewers with prevent-self-review |
| Canary / progressive delivery (Kubernetes) | **Argo Rollouts** (Rollout CRD replaces Deployment; canary/blue-green with metric analysis; pairs with Argo CD) vs **Flagger** (wraps existing Deployments with a Canary CRD; pairs with Flux/service mesh) | Argo Rollouts + Argo CD if AKS is the target; Flagger if Flux or a mesh is already standard |
| Canary (serverless containers) | **Azure Container Apps** multiple-revision mode: per-revision traffic weights (e.g. 90/10), revision labels for pre-traffic testing, rollback = shift weight back | Simplest production target for the reference app's three FastAPI services; `Deployer` adapter drives weights from FORGE |
| Automated rollback | Metric analysis during rollout (error rate, latency); **SLO burn-rate alerts** (multi-window) | Rollback triggers combine standard SLOs (5xx, p95 latency) with **AI-specific signals**: guardrail block rate, disposition mix shift (e.g. spike in `failed_idv`/`abandoned`), first-audio p95, online eval failures on sampled calls *(burn-rate specifics not researched in this pass)* |
| Feature flags | OpenFeature (vendor-neutral API) + a provider (flagd OSS, LaunchDarkly, Azure App Configuration) | Risky behaviour (new journey, new VAD settings) ships dark behind flags; FORGE records flag state as release evidence *(not researched in this pass)* |
| Voice-specific release safety | Shadow replay of recorded (redacted) calls against the candidate; telephony test numbers; per-region voice availability | Shadow replay is a required canary step for R2+ voice changes |

## Sources

- HVE Core: https://github.com/microsoft/hve-core · https://microsoft.github.io/hve-core/docs/rpi/why-rpi · https://microsoft.github.io/hve-core/docs/rpi
- Spec Kit: https://github.github.com/spec-kit/ · https://developer.microsoft.com/blog/spec-driven-development-spec-kit/
- Superpowers: https://cdn.jsdelivr.net/gh/obra/superpowers@main/README.md · https://mintlify.com/obra/superpowers/concepts/workflow
- Grill Me: https://www.aihero.dev/skills-grill-me · https://www.skills.sh/mattpocock/skills/grill-me · https://newsletter.pragmaticengineer.com/p/ai-skills-with-matt-pocock
- OWASP Agentic Top 10: https://genai.owasp.org/resource/owasp-top-10-for-agentic-applications-for-2026 · https://genai.owasp.org/2025/12/09/owasp-top-10-for-agentic-applications-the-benchmark-for-agentic-security-in-the-age-of-autonomous-ai/ · https://www.f5.com/de_de/glossary/owasp-top-10-for-agentic-ai-applications
- OWASP AISVS: https://github.com/OWASP/AISVS · https://owasp.org/projects/artificial-intelligence-security-verification-standard-aisvs-docs · https://www.lrqa.com/en/cyber-labs/owasp-aisvs-1.0/
- NIST: https://csrc.nist.gov/pubs/sp/800/218/a/final · https://www.nist.gov/publications/artificial-intelligence-risk-management-framework-generative-artificial-intelligence · https://airc.nist.gov/technical-reports
- MAESTRO: https://cloudsecurityalliance.org/blog/2025/02/06/agentic-ai-threat-modeling-framework-maestro · https://github.com/CloudSecurityAlliance/MAESTRO · https://bishopfox.com/blog/taking-maestro-in-stride-ai-threat-modeling-frameworks
- DeepEval: https://deepeval.com/blog/top-5-open-source-voice-ai-evaluation-tools · https://raw.githubusercontent.com/confident-ai/deepeval/696248fd7f8b4db1aa0d4f05cee22c3d2cc5857b/README.md
- Foundry evaluators: https://learn.microsoft.com/azure/foundry/concepts/evaluation-evaluators/agent-evaluators · https://learn.microsoft.com/azure/ai-foundry/how-to/develop/agent-evaluate-sdk
- PyRIT / red teaming: https://microsoft.github.io/PyRIT/latest/blog/2026-09-03-adversarial-model-selection · https://www.promptfoo.dev/blog/promptfoo-vs-pyrit/ · https://www.beri.net/article/garak-vs-pyrit-vs-promptfoo-ai-red-teaming-tools-agents-2026 · https://cloudsecurityalliance.org/artifacts/evaluating-pyrit-for-agentic-ai-red-teaming
- Voice evaluation: https://sierra.ai/blog/tau-voice-benchmarking-real-time-voice-agents-on-real-world-tasks · https://huggingface.co/blog/ServiceNow-AI/eva · https://developers.openai.com/cookbook/examples/audio/voice_agent_evaluation · https://langwatch.ai/blog/best-voice-agent-testing-platforms · https://arxiv.org/pdf/2611.19118
- τ-bench: https://arxiv.org/pdf/2406.12045 · https://arxiv.org/pdf/2506.07982 · https://github.com/amazon-agi/tau2-bench-verified · https://arxiv.org/pdf/2507.02825
- Orchestration: https://temporal.io/blog/temporal-langgraph-plugin-durable-execution · https://langchain.com/resources/langgraph-vs-temporal · https://docs.dbos.dev/ai/ai-quickstart · https://github.com/DBOS-project/dbos-transact-py · https://arize.com/resources/best-agent-orchestration-tools/
- Claude Code headless / SDK: https://code.claude.com/docs/en/headless · https://code.claude.com/docs/en/agent-sdk/overview.md
- Codex: https://developers.openai.com/codex/noninteractive · https://developers.openai.com/codex/cli/reference · https://help.openai.com/en/articles/11369540-using-codex-cli
- ACP: https://zed.dev/acp · https://zed.dev/blog/claude-code-via-acp · https://zed.dev/blog/codex-is-live-in-zed
- Inspect AI: https://inspect.aisi.org.uk · https://aisi.gov.uk/blog/the-inspect-sandboxing-toolkit-scalable-and-secure-ai-agent-evaluations
- MCP security: https://pypi.org/project/mcp-scan/0.4.2/ · https://labs.cloudsecurityalliance.org/wp-content/uploads/2026/05/CSA_whitepaper_mcp_security_tool_poisoning_20260506-csa-styled.pdf
- OpenTelemetry GenAI: https://opentelemetry.io/docs/specs/semconv/gen-ai/gen-ai-agent-spans/index.md · https://arize.com/docs/phoenix/release-notes/05-2026/05-15-2026-otel-semconv-conversion.md · https://www.dash0.com/knowledge/opentelemetry-genai-semantic-conventions-explained
- Context engineering: https://www.anthropic.com/engineering/effective-context-engineering-for-ai-agents
- CI/CD & progressive delivery: https://docs.github.com/en/actions/reference/workflows-and-actions/deployments-and-environments · https://docs.github.com/en/actions/how-tos/deploy/configure-and-manage-deployments/review-deployments · https://learn.microsoft.com/azure/container-apps/traffic-splitting · https://learn.microsoft.com/azure/container-apps/revisions · https://cncf.io/blog/2024/02/27/flagger-vs-argo-rollouts-vs-service-meshes-a-guide-to-progressive-delivery-in-kubernetes · https://oneuptime.com/blog/post/2026-02-26-argocd-rollouts-vs-flagger/view
