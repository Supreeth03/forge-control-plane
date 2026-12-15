"""Core domain vocabulary. Pure data: no I/O, no framework imports.

Every other module speaks in these types, so storage, engines and agent runtimes can be swapped
without changing what the system *means*.
"""
from __future__ import annotations

from datetime import datetime, timezone
from enum import IntEnum, StrEnum
from typing import Any, Literal

from pydantic import BaseModel, Field


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class RiskClass(IntEnum):
    """How dangerous a change is. Decides which gates and approvals apply."""

    R0 = 0  # trivial: docs, comments
    R1 = 1  # normal
    R2 = 2  # sensitive: business logic, tool schemas, guardrails
    R3 = 3  # critical: identity, PII, authorization, secrets, FORGE policy itself

    def __str__(self) -> str:  # "R3"
        return self.name


class ActorKind(StrEnum):
    HUMAN = "human"
    AGENT = "agent"
    SYSTEM = "system"  # a FORGE deterministic runner (test runner, scanner, gate evaluator)


class Actor(BaseModel):
    """Who did something. Separation of duties is checked on these fields."""

    id: str                                   # e.g. "alice", "mission:M-0142", "runner:pytest"
    kind: ActorKind
    role: str | None = None                   # builder, verifier, test_designer, ...
    runtime: str | None = None                # claude_sdk, codex_cli, copilot_cli, ...
    model_family: str | None = None           # anthropic, openai, ...
    mission_id: str | None = None


class WorkItem(BaseModel):
    id: str
    title: str
    body: str = ""                            # UNTRUSTED text (tickets can carry injected instructions)
    source: str = "local"                     # local | jira | github
    created_at: datetime = Field(default_factory=utcnow)


class AcceptanceCriterion(BaseModel):
    id: str
    given: str
    when: str
    then: str


class ChangeContract(BaseModel):
    """The agreed definition of done for one work item."""

    work_item: str
    version: int = 1
    criteria: list[AcceptanceCriterion] = []
    invariants: list[str] = []                # blueprint invariant ids that must keep holding
    eval_obligations: list[str] = []          # suites/scenarios that must run
    allowed_paths: list[str] = []             # blast radius (globs)
    risk: RiskClass = RiskClass.R1
    open_decisions: list[str] = []


EvidenceKind = Literal[
    "tests", "heldout_tests", "mutation", "safety_evals", "agent_evals", "voice_evals",
    "secret_scan", "sast", "sca", "redteam", "diff_audit", "review", "approval", "budget",
]


class Evidence(BaseModel):
    """Objective proof produced by running something. Gates consume only this."""

    id: str
    kind: EvidenceKind
    subject: str                              # work item id
    commit: str                               # exact code version the evidence is about
    produced_by: Actor
    about_actor: Actor | None = None          # for reviews/approvals: whose work is being judged
    data: dict[str, Any] = {}
    created_at: datetime = Field(default_factory=utcnow)


class VerdictStatus(StrEnum):
    PASS = "pass"
    FAIL = "fail"
    INCONCLUSIVE = "inconclusive"             # e.g. budget exhausted: never treated as pass


class Verdict(BaseModel):
    gate: str
    subject: str
    commit: str
    status: VerdictStatus
    reasons: list[str] = []
    evidence_ids: list[str] = []
    decided_at: datetime = Field(default_factory=utcnow)
