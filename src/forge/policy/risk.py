"""Deterministic risk classifier. Agents may argue a class UP, never down."""
from __future__ import annotations

from dataclasses import dataclass, field

from forge.kernel.models import RiskClass
from forge.policy.paths import is_protected, matches

DEPENDENCY_FILES = ("requirements*.txt", "**/requirements*.txt", "pyproject.toml", "**/pyproject.toml",
                    "package.json", "**/package.json", "uv.lock", "poetry.lock", "package-lock.json",
                    "**/package-lock.json", "Pipfile", "Pipfile.lock")
DOC_ONLY = ("**/*.md", "**/*.rst", "**/*.txt", "docs/**", "**/*.png", "**/*.jpg", "**/*.svg")


@dataclass
class RiskAssessment:
    risk: RiskClass
    reasons: list[str] = field(default_factory=list)


def classify(changed_paths: list[str], criticality: dict[str, RiskClass] | None = None,
             floor: RiskClass = RiskClass.R0, argued: RiskClass | None = None) -> RiskAssessment:
    """`criticality` maps globs (from the blueprint) to the risk class of what lives there.

    Example for the reference app: {"services/agent_runtime/journeys/idv.py": R3, "services/mcp_gateway/**": R3,
    "services/agent_runtime/guardrails.py": R2, "frontend/**": R1}
    """
    criticality = criticality or {}
    risk, reasons = floor, []

    def bump(to: RiskClass, why: str) -> None:
        nonlocal risk
        reasons.append(why)
        if to > risk:
            risk = to

    for p in changed_paths:
        if is_protected(p) or matches(p, ".forge/**"):
            bump(RiskClass.R3, f"{p}: FORGE policy/evaluation file (human-authored change only)")
            continue
        hit = False
        for glob, cls in criticality.items():
            if matches(p, glob):
                bump(cls, f"{p}: blueprint criticality {cls} ({glob})")
                hit = True
        if any(matches(p, d) for d in DEPENDENCY_FILES):
            bump(RiskClass.R1, f"{p}: dependency manifest changed")
            hit = True
        if not hit and not any(matches(p, d) for d in DOC_ONLY):
            bump(RiskClass.R1, f"{p}: code change")
    if argued is not None and argued > risk:
        bump(argued, f"raised to {argued} by agent/human argument")
    if not reasons:
        reasons.append("documentation-only change")
    return RiskAssessment(risk, reasons)
