"""Separation of duties: nobody (human or agent) judges their own work."""
from __future__ import annotations

from forge.kernel.models import Actor, ActorKind, RiskClass


class IndependenceViolation(Exception):
    pass


def check_review_independence(producer: Actor, reviewer: Actor, risk: RiskClass) -> None:
    """Raise if `reviewer` may not review `producer`'s work at this risk level.

    Rules:
      * the same actor, or the same mission, can never review itself;
      * an agent reviewer of agent work needs a *different model family* at R2+ (independent blind spots);
      * an agent reviewer must declare its model family (unknown family cannot prove independence).
    """
    if reviewer.id == producer.id:
        raise IndependenceViolation(f"{reviewer.id} cannot review its own work")
    if producer.mission_id and reviewer.mission_id == producer.mission_id:
        raise IndependenceViolation(f"mission {producer.mission_id} cannot review itself")
    if reviewer.kind == ActorKind.AGENT and producer.kind == ActorKind.AGENT:
        if not reviewer.model_family or not producer.model_family:
            raise IndependenceViolation("agent review requires known model families for both sides")
        if risk >= RiskClass.R2 and reviewer.model_family == producer.model_family:
            raise IndependenceViolation(
                f"{risk} requires a cross-family reviewer (both are {producer.model_family})")


def check_approver(approver: Actor) -> None:
    """Release approvals must come from a human identity, never from an agent or a script."""
    if approver.kind != ActorKind.HUMAN:
        raise IndependenceViolation(f"approvals must be human; got {approver.kind} '{approver.id}'")
