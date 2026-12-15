"""`forge onboard`: preflight → init → deterministic blueprint → baseline tests → Baseline Evidence Report.

Every step writes to the project's ledger. The report contains only facts with their source; it never
contains secret values.
"""
from __future__ import annotations

import getpass
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import yaml

from forge.blueprint.extract import Blueprint, extract
from forge.blueprint.store import save
from forge.home import ProjectHome, project_home
from forge.ledger.ledger import Ledger
from forge.onboarding.baseline import TestRun, run_baseline
from forge.onboarding.preflight import PreflightReport, run_preflight
from forge.onboarding.scaffold import scaffold

REPORT = Path(".forge") / "blueprint" / "baseline-report.md"
CI_GLOBS = (".github/workflows", ".gitlab-ci.yml", "azure-pipelines.yml", "Jenkinsfile", ".circleci")


@dataclass
class OnboardResult:
    project: ProjectHome
    preflight: PreflightReport
    blueprint: Blueprint | None = None
    baseline: TestRun | None = None
    findings: list[dict] = field(default_factory=list)
    report_path: Path | None = None

    @property
    def blocked(self) -> bool:
        return self.preflight.blocked


def load_profile(repo: Path) -> dict:
    p = repo / ".forge" / "project.yaml"
    if not p.exists():
        return {}
    return yaml.safe_load(p.read_text(encoding="utf-8")) or {}


def derive_findings(repo: Path, bp: Blueprint, run: TestRun | None, pf: PreflightReport) -> list[dict]:
    f: list[dict] = []
    # documentation drift on test counts
    actual_fns = sum(e.attrs["functions"] for e in bp.by_kind("tests"))
    collected = (run.passed + run.failed + run.errors + run.skipped) if run else None
    for e in bp.by_kind("doc_claim"):
        claim = e.attrs["claims_tests"]
        reference = collected if collected else actual_fns
        # claims far below the total are usually about a subset ("Journey Manager (9 tests)"), not drift
        if claim != reference and claim >= 0.2 * reference:
            f.append({"id": "DOC-DRIFT-TESTS", "severity": "medium", "where": e.anchors[0],
                      "detail": f"doc claims {claim} tests; reality: {collected if collected else '?'} collected, "
                                f"{actual_fns} test functions"})
    # env names used in code but not documented in .env.example
    code_env = {e.name for e in bp.by_kind("env") if any(not a.split(":")[0].endswith(".env.example") for a in e.anchors)}
    documented = {e.name for e in bp.by_kind("env") if any(a.split(":")[0].endswith(".env.example") for a in e.anchors)}
    if documented:
        missing = sorted(code_env - documented)
        if missing:
            f.append({"id": "ENV-UNDOCUMENTED", "severity": "low", "where": ".env.example",
                      "detail": f"{len(missing)} env vars read by code but not in .env.example: " + ", ".join(missing)})
    deps = bp.by_kind("dependency")
    unpinned = [d.name for d in deps if not d.attrs.get("pinned")]
    if deps and unpinned:
        f.append({"id": "DEPS-UNPINNED", "severity": "medium", "where": "requirements/package manifests",
                  "detail": f"{len(unpinned)}/{len(deps)} dependencies not pinned to exact versions"})
    if not any((repo / g).exists() for g in CI_GLOBS):
        f.append({"id": "NO-CI", "severity": "medium", "where": ".", "detail": "no CI pipeline configuration found"})
    for e in bp.by_kind("extraction_gap"):
        f.append({"id": "EXTRACTION-GAP", "severity": "low", "where": e.anchors[0], "detail": e.attrs["reason"]})
    if run and run.timed_out:
        f.append({"id": "BASELINE-TIMEOUT", "severity": "high", "where": run.command,
                  "detail": f"baseline tests did not finish within {run.duration_s:.0f}s (process tree killed); "
                            f"partial counts are not reliable"})
    elif run and not run.ok:
        f.append({"id": "BASELINE-RED", "severity": "high", "where": run.command,
                  "detail": f"baseline tests not green: {run.passed} passed, {run.failed} failed, {run.errors} errors"})
    for p in pf.findings:
        if p.severity != "info":
            f.append({"id": p.id, "severity": p.severity, "where": p.path, "detail": p.detail})
    return f


def render_report(r: OnboardResult) -> str:
    bp, run = r.blueprint, r.baseline
    lines = [f"# Baseline Evidence Report", "",
             f"- Project: `{r.project.project_id}`  ·  Commit: `{bp.commit[:12] if bp else '?'}`  ·  "
             f"Generated: {datetime.now(timezone.utc).isoformat(timespec='seconds')}",
             "- Produced by FORGE deterministic onboarding (no LLM). Every fact cites its source in "
             "`.forge/blueprint/extracted.yaml`.", ""]
    if bp:
        lines += ["## System inventory (extracted)", "", "| Kind | Count |", "|---|---|"]
        lines += [f"| {k} | {v} |" for k, v in bp.summary().items()]
        lines += ["", "### Services"] + [f"- `{e.name}` ports {e.attrs['ports']} ({e.anchors[0]})" for e in bp.by_kind("service")]
        lines += ["", "### MCP scopes and tools"]
        for s in bp.by_kind("mcp_server"):
            tools = [t.name for t in bp.by_kind("mcp_tool") if t.attrs["server"] == s.name]
            lines.append(f"- **{s.name}** ({len(tools)}): {', '.join(tools)}")
        shared = [t.name for t in bp.by_kind("mcp_tool") if t.attrs["server"] == "*shared*"]
        if shared:
            lines.append(f"- *registered on every scope via helper*: {', '.join(shared)}")
        lines += ["", "### LLM function tools"] + [f"- `{e.name}({', '.join(e.attrs['params'])})` ({e.anchors[0]})"
                                                   for e in bp.by_kind("llm_tool")]
    lines += ["", "## Baseline test run (clean checkout of HEAD)", ""]
    if run:
        verdict = "TIMEOUT" if run.timed_out else ("GREEN" if run.ok else "RED")
        lines += [f"- Command: `{run.command}`", f"- Result: **{verdict}**: {run.passed} passed, "
                  f"{run.failed} failed, {run.errors} errors, {run.skipped} skipped in {run.duration_s:.0f}s"]
    else:
        lines.append("- Not run (no `tests.fast` command in `.forge/project.yaml`).")
    lines += ["", "## Findings", "", "| Severity | ID | Where | Detail |", "|---|---|---|---|"]
    order = {"critical": 0, "high": 1, "medium": 2, "low": 3}
    for x in sorted(r.findings, key=lambda x: order.get(x["severity"], 9)):
        lines.append(f"| {x['severity']} | {x['id']} | `{x['where']}` | {x['detail']} |")
    if not r.findings:
        lines.append("| - | - | - | none |")
    return "\n".join(lines) + "\n"


def onboard(repo: str | Path, home: str | Path | None = None, run_tests: bool = True,
            timeout_s: int = 1800) -> OnboardResult:
    repo = Path(repo).resolve()
    ph = project_home(repo, home).ensure(repo)
    actor = f"human:{getpass.getuser()}"
    with Ledger(ph.ledger_path) as led:
        pf = run_preflight(repo)
        led.append("preflight.run", actor, ph.project_id, {"blocked": pf.blocked, "ids": sorted(pf.ids())})
        res = OnboardResult(ph, pf)
        if pf.blocked:
            return res
        created = scaffold(repo)
        led.append("project.initialized", actor, ph.project_id, {"created": created})
        bp = extract(repo)
        save(bp, repo)
        res.blueprint = bp
        led.append("blueprint.extracted", "system:extractor", ph.project_id, {"commit": bp.commit, **bp.summary()})
        cmd = ((load_profile(repo).get("tests") or {}).get("fast"))
        if run_tests and cmd:
            run = run_baseline(repo, cmd, ph.worktrees, timeout_s=timeout_s)
            res.baseline = run
            led.append("evidence.tests", "runner:baseline", ph.project_id,
                       {"commit": run.commit, **run.as_evidence_data()})
        res.findings = derive_findings(repo, bp, res.baseline, pf)
        report = repo / REPORT
        report.write_text(render_report(res), encoding="utf-8")
        res.report_path = report
        led.append("onboarding.report", "system:onboard", ph.project_id,
                   {"findings": [x["id"] for x in res.findings], "report": str(REPORT)})
    return res
