"""Gates: deterministic turnstiles that open only when evidence satisfies the rules.

A gate never trusts narrative. It looks only at `Evidence` objects for the exact commit under
review, checks who produced them, and returns a `Verdict` that cites the evidence it consumed.
Missing, stale (other commit) or self-produced evidence is a FAIL, never a pass.
"""
from __future__ import annotations

import operator
from typing import Any, Literal

import yaml
from pydantic import BaseModel

from forge.kernel.models import Actor, ActorKind, Evidence, RiskClass, Verdict, VerdictStatus
from forge.policy.duties import IndependenceViolation, check_approver, check_review_independence

_OPS = {"==": operator.eq, "!=": operator.ne, ">=": operator.ge, "<=": operator.le,
        ">": operator.gt, "<": operator.lt}


class Check(BaseModel):
    field: str                                  # key in Evidence.data (dotted path allowed)
    op: Literal["==", "!=", ">=", "<=", ">", "<"]
    value: Any


class Requirement(BaseModel):
    kind: str                                   # EvidenceKind
    checks: list[Check] = []
    produced_by: Literal["system", "human", "agent", "any"] = "system"
    independent_review: bool = False            # for kind == review
    human_approval: bool = False                # for kind == approval
    min_count: int = 1                          # e.g. two independent reviews


class Gate(BaseModel):
    name: str
    applies_from: RiskClass = RiskClass.R0      # gate applies to changes at or above this class
    requirements: list[Requirement]


def _get(data: dict, dotted: str) -> Any:
    cur: Any = data
    for part in dotted.split("."):
        if not isinstance(cur, dict) or part not in cur:
            raise KeyError(dotted)
        cur = cur[part]
    return cur


def evaluate(gate: Gate, subject: str, commit: str, risk: RiskClass, evidence: list[Evidence],
             producer: Actor | None = None) -> Verdict:
    """`producer` = the actor whose change is being gated (needed for independence checks)."""
    if risk < gate.applies_from:
        return Verdict(gate=gate.name, subject=subject, commit=commit, status=VerdictStatus.PASS,
                       reasons=[f"not required below {gate.applies_from} (change is {risk})"])
    reasons: list[str] = []
    used: list[str] = []
    failed = False
    for req in gate.requirements:
        candidates = [e for e in evidence if e.kind == req.kind and e.subject == subject]
        # evidence ids are unique: the same record repeated is counted ONCE; two different records sharing an id
        # (forgery / replay confusion) fail the gate outright
        by_id: dict[str, Evidence] = {}
        conflict = False
        for e in candidates:
            if e.id in by_id and by_id[e.id].model_dump(mode="json") != e.model_dump(mode="json"):
                conflict = True
            by_id.setdefault(e.id, e)
        if conflict:
            failed = True
            reasons.append(f"{req.kind}: conflicting evidence records share an id")
            continue
        candidates = list(by_id.values())
        stale = [e for e in candidates if e.commit != commit]
        fresh = [e for e in candidates if e.commit == commit]
        if not fresh:
            failed = True
            reasons.append(f"{req.kind}: missing evidence for commit {commit[:12]}"
                           + (f" ({len(stale)} stale item(s) for other commits ignored)" if stale else ""))
            continue
        # Conservative rule: EVERY fresh item must be acceptable. A failing re-run on the same commit
        # (flakiness), a blocking review, or a self-produced item fails the gate even if another passes.
        good: list[Evidence] = []
        bad = False
        for e in fresh:
            problem = _problem(req, e, risk, producer)
            if problem:
                bad = True
                reasons.append(f"{req.kind} [{e.id}]: {problem}")
            else:
                good.append(e)
        if bad:
            failed = True
            continue
        distinct = {e.produced_by.id for e in good}
        needed = req.min_count
        if (req.independent_review or req.human_approval) and len(distinct) < needed:
            failed = True
            reasons.append(f"{req.kind}: need {needed} independent item(s), have {len(distinct)}")
            continue
        if len(good) < needed:
            failed = True
            reasons.append(f"{req.kind}: need {needed} item(s), have {len(good)}")
            continue
        used.extend(e.id for e in good)
        reasons.append(f"{req.kind}: ok ({len(good)} item(s))")
    status = VerdictStatus.FAIL if failed else VerdictStatus.PASS
    return Verdict(gate=gate.name, subject=subject, commit=commit, status=status, reasons=reasons,
                   evidence_ids=used)


def _problem(req: Requirement, e: Evidence, risk: RiskClass, producer: Actor | None) -> str | None:
    if req.produced_by != "any" and e.produced_by.kind != ActorKind(req.produced_by):
        return f"must be produced by a {req.produced_by} runner, got {e.produced_by.kind} '{e.produced_by.id}'"
    if producer is not None and e.produced_by.id == producer.id:
        return "produced by the same actor whose change is being gated (self-certification)"
    if req.independent_review:
        if producer is None:
            return "independence cannot be checked: producer unknown"
        try:
            check_review_independence(producer, e.produced_by, risk)
        except IndependenceViolation as ex:
            return str(ex)
    if req.human_approval:
        try:
            check_approver(e.produced_by)
        except IndependenceViolation as ex:
            return str(ex)
        if e.data.get("decision") != "approve":      # a human REJECT must never open a gate
            return f"approval decision is {e.data.get('decision')!r}, not 'approve'"
    if req.independent_review and e.data.get("blocking_findings", None) != 0:
        return f"review must state blocking_findings == 0 (got {e.data.get('blocking_findings')!r})"
    for c in req.checks:
        try:
            actual = _get(e.data, c.field)
        except KeyError:
            return f"field '{c.field}' missing"
        try:
            ok = _OPS[c.op](actual, c.value)
        except TypeError:
            return f"field '{c.field}' has incomparable value {actual!r}"
        if not ok:
            return f"{c.field} = {actual!r}, required {c.op} {c.value!r}"
    return None


def load_gates(path_or_text: str) -> list[Gate]:
    text = path_or_text
    if "\n" not in path_or_text and path_or_text.endswith((".yaml", ".yml")):
        with open(path_or_text, encoding="utf-8") as f:
            text = f.read()
    raw = yaml.safe_load(text) or {}
    gates = []
    for name, spec in (raw.get("gates") or {}).items():
        spec = dict(spec)
        if "applies_from" in spec:
            spec["applies_from"] = RiskClass[spec["applies_from"]]
        gates.append(Gate(name=name, **spec))
    return gates


def evaluate_all(gates: list[Gate], subject: str, commit: str, risk: RiskClass, evidence: list[Evidence],
                 producer: Actor | None = None) -> tuple[bool, list[Verdict]]:
    verdicts = [evaluate(g, subject, commit, risk, evidence, producer) for g in gates]
    return all(v.status == VerdictStatus.PASS for v in verdicts), verdicts
