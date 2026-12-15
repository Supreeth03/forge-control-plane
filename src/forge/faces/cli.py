"""`forge` command-line interface (operator face). An MCP face exposing the same operations comes next."""
from __future__ import annotations

import getpass
import json
import sys
from pathlib import Path
from typing import Optional

import typer

from forge.engine import lifecycle
from forge.kernel.models import RiskClass
from forge.ledger.ledger import Ledger
from forge.missions.audit import audit, changes_from_git
from forge.onboarding.preflight import run_preflight
from forge.onboarding.scaffold import scaffold
import sys as _sys

from forge.policy.approval import ApprovalRefused, popup_code, request_tty_approval
from forge.policy.risk import classify

app = typer.Typer(no_args_is_help=True, add_completion=False, help="FORGE: agents propose; FORGE disposes.")
ledger_app = typer.Typer(no_args_is_help=True, help="Evidence ledger.")
app.add_typer(ledger_app, name="ledger")
bp_app = typer.Typer(no_args_is_help=True, help="System Blueprint.")
app.add_typer(bp_app, name="blueprint")

_SEV_ORDER = {"critical": 0, "high": 1, "info": 2}


def _ledger(home: Optional[Path]) -> Ledger:
    h = home or lifecycle.forge_home()
    return Ledger(Path(h) / "ledger.sqlite")


@app.command()
def preflight(repo: Path, as_json: bool = typer.Option(False, "--json")) -> None:
    """Safety checks before any agent reads REPO. Exit code 2 if onboarding is blocked."""
    rep = run_preflight(repo)
    if as_json:
        typer.echo(json.dumps({"repo": rep.repo, "blocked": rep.blocked,
                               "findings": [f.__dict__ for f in rep.findings]}, indent=2))
    else:
        typer.echo(f"Preflight: {rep.repo}")
        for f in sorted(rep.findings, key=lambda f: _SEV_ORDER[f.severity]):
            typer.echo(f"  [{f.severity.upper():8}] {f.id:22} {f.path}\n             {f.detail}\n"
                       f"             → {f.remedy}")
        typer.echo("BLOCKED: fix critical findings before onboarding." if rep.blocked else "OK to onboard.")
    raise typer.Exit(2 if rep.blocked else 0)


@app.command()
def init(repo: Path, home: Optional[Path] = typer.Option(None, help="FORGE home (ledger, engine state)")) -> None:
    """Onboard REPO: run preflight, refuse on critical findings, then create .forge/."""
    rep = run_preflight(repo)
    with _ledger(home) as led:
        led.append("preflight.run", f"human:{getpass.getuser()}", str(Path(repo).resolve()),
                   {"blocked": rep.blocked, "finding_ids": sorted(rep.ids())})
        if rep.blocked:
            typer.echo("Refusing to onboard. Critical findings:")
            for f in rep.findings:
                if f.severity == "critical":
                    typer.echo(f"  {f.id}: {f.path}: {f.detail}\n    → {f.remedy}")
            raise typer.Exit(2)
        created = scaffold(repo)
        led.append("project.initialized", f"human:{getpass.getuser()}", str(Path(repo).resolve()),
                   {"created": created})
    typer.echo("Initialised .forge/:\n  " + "\n  ".join(created or ["(already present)"]))


@app.command("audit")
def audit_cmd(repo: Path, base: str = typer.Option(..., help="base commit"),
              head: Optional[str] = typer.Option(None, help="head commit (default: working tree)"),
              allow: list[str] = typer.Option(None, help="allowed path globs (blast radius)"),
              as_json: bool = typer.Option(False, "--json")) -> None:
    """Diff audit of what changed between BASE and HEAD. Exit 3 if the change is voided."""
    rep = audit(changes_from_git(repo, base, head), allowed_paths=allow or None)
    if as_json:
        typer.echo(json.dumps(rep.to_dict(), indent=2))
    else:
        for f in rep.findings:
            typer.echo(f"  [{f.severity.upper():6}] {f.rule:16} {f.path}: {f.detail}")
        typer.echo("VOIDED" if rep.voided else ("NEEDS INDEPENDENT REVIEW" if rep.needs_review else "CLEAN"))
    raise typer.Exit(3 if rep.voided else 0)


@app.command()
def risk(paths: list[str]) -> None:
    """Classify the risk of a change touching PATHS (no blueprint criticality yet)."""
    a = classify(paths)
    typer.echo(f"{a.risk}\n  " + "\n  ".join(a.reasons))


@ledger_app.command("verify")
def ledger_verify(home: Optional[Path] = typer.Option(None), expected_head: Optional[str] = None) -> None:
    """Verify the hash chain. Exit 4 on tampering."""
    with _ledger(home) as led:
        r = led.verify(expected_head)
    if r.ok:
        typer.echo(f"OK: {r.entries} entries, head {r.head}")
    else:
        typer.echo(f"TAMPERED at seq {r.first_bad_seq}: {r.problem}")
        raise typer.Exit(4)


@ledger_app.command("show")
def ledger_show(subject: Optional[str] = None, home: Optional[Path] = typer.Option(None)) -> None:
    with _ledger(home) as led:
        for e in led.entries(subject=subject):
            typer.echo(f"{e.seq:5} {e.ts[:19]} {e.kind:20} {e.actor:22} {e.subject} {json.dumps(e.payload)}")


@app.command()
def run(work_item: str, approval: bool = typer.Option(False, help="wait for human approval at the end"),
        home: Optional[Path] = typer.Option(None)) -> None:
    """Start (or resume) the durable lifecycle for WORK_ITEM. Phase 0: stage bodies are placeholders."""
    lifecycle.init_engine(home)
    try:
        handle = lifecycle.start(work_item, approval)
    except Exception:  # already started: resume instead
        handle = None
    result = handle.get_result() if handle else lifecycle.resume_result(work_item)
    typer.echo(json.dumps(result, indent=2))


@app.command()
def approve(work_item: str, decision: str = typer.Option("approve"), home: Optional[Path] = typer.Option(None)) -> None:
    """Record a HUMAN approval for WORK_ITEM. Requires an interactive terminal and a typed one-time code."""
    try:
        ok = request_tty_approval(f"Work item: {work_item}", decision,
                                  out_of_band=popup_code if _sys.platform == "win32" else None)
    except ApprovalRefused as e:
        typer.echo(f"REFUSED: {e}")
        raise typer.Exit(5)
    lifecycle.init_engine(home)
    with _ledger(home) as led:
        led.append("approval.given", ok.approver, work_item, {"decision": decision, "method": ok.method})
    lifecycle.approve(work_item, decision)
    typer.echo(f"{decision} recorded for {work_item} by {ok.approver}")


@bp_app.command("extract")
def bp_extract(repo: Path) -> None:
    """Deterministically extract the blueprint skeleton from REPO's tracked code."""
    from forge.blueprint.extract import extract
    from forge.blueprint.store import save
    bp = extract(repo)
    path = save(bp, repo)
    typer.echo(f"{path}  (commit {bp.commit[:12]})")
    for k, v in bp.summary().items():
        typer.echo(f"  {k:16} {v}")


@bp_app.command("drift")
def bp_drift(repo: Path) -> None:
    """Compare the stored blueprint with the code now. Exit 6 on drift."""
    from forge.blueprint.store import drift
    d = drift(repo)
    if d.clean:
        typer.echo("No drift.")
        return
    typer.echo("DRIFT:")
    for line in d.lines():
        typer.echo("  " + line)
    raise typer.Exit(6)


@app.command()
def onboard(repo: Path, home: Optional[Path] = typer.Option(None), tests: bool = typer.Option(True),
            timeout: int = typer.Option(1800, help="baseline test timeout (s)")) -> None:
    """Preflight → init → blueprint → baseline tests → Baseline Evidence Report."""
    from forge.onboarding.onboard import onboard as run_onboard
    r = run_onboard(repo, home, run_tests=tests, timeout_s=timeout)
    if r.blocked:
        typer.echo("BLOCKED by preflight; run `forge preflight` for details.")
        raise typer.Exit(2)
    typer.echo(f"Project {r.project.project_id}: report at {r.report_path}")
    for f in r.findings:
        typer.echo(f"  [{f['severity']:8}] {f['id']}: {f['detail'][:110]}")


work_app = typer.Typer(no_args_is_help=True, help="Work items: contract → tests → build → verify → review → gates.")
app.add_typer(work_app, name="work")


@work_app.command("run")
def work_run(repo: Path, item: str, home: Optional[Path] = typer.Option(None)) -> None:
    """Run the full durable pipeline for ITEM (needs .forge/contracts/ITEM/contract.yaml). Resumes after a crash."""
    from forge.pipeline.flow import run
    st = run(repo, item, home)
    typer.echo(json.dumps({"status": st["status"], "reason": st.get("reason"),
                           "gates_failing": (st.get("gates") or {}).get("failing"),
                           "final": st.get("final"), "report": st.get("readiness_report")}, indent=2))


@work_app.command("intake")
def work_intake(repo: Path, story: Path, item: str, home: Optional[Path] = typer.Option(None)) -> None:
    """Draft ITEM's contract from a Jira-style STORY file (agent drafts read-only; FORGE validates)."""
    from forge.pipeline.intake import intake
    r = intake(repo, story, item, home)
    typer.echo(json.dumps({k: r[k] for k in ("status", "item", "cost_usd") if k in r} |
                          {"contract": r.get("contract"), "errors": [x["errors"] for x in r["rounds"]]}, indent=2))
    if r["status"] != "drafted":
        raise typer.Exit(4)


@work_app.command("resume")
def work_resume(repo: Path, item: str, home: Optional[Path] = typer.Option(None),
                from_step: Optional[int] = typer.Option(None, help="fork from this step id instead of auto-detecting")) -> None:
    """Resume ITEM from its failed or rejected step (newest attempt; finished steps are not repeated)."""
    from forge.pipeline.flow import resume
    st = resume(repo, item, home, from_step)
    typer.echo(json.dumps({"status": st["status"], "reason": st.get("reason"),
                           "gates_failing": (st.get("gates") or {}).get("failing"),
                           "final": st.get("final"), "report": st.get("readiness_report")}, indent=2))


@work_app.command("approve")
def work_approve(repo: Path, item: str, home: Optional[Path] = typer.Option(None)) -> None:
    """HUMAN approval (terminal + popup code) → re-check gates → fast-forward merge. Never merges on failing gates."""
    from forge.pipeline.flow import approve_and_merge
    typer.echo(json.dumps(approve_and_merge(repo, item, home), indent=2))


sec_app = typer.Typer(no_args_is_help=True, help="Security scanning (containerised: gitleaks, semgrep, pip-audit, npm audit).")
app.add_typer(sec_app, name="security")


@sec_app.command("scan")
def security_scan(repo: Path, home: Optional[Path] = typer.Option(None),
                  image: Optional[str] = typer.Option(None, help="project test image to audit installed packages")) -> None:
    """Scan HEAD of REPO (read-only, in containers). Exit 8 if any scanner failed to run or found secrets."""
    import time as _t
    from forge.home import project_home
    from forge.security.scanners import scan_repo
    ph = project_home(repo, home).ensure(repo)
    img = image or ((__import__("yaml").safe_load((Path(repo) / ".forge" / "project.yaml").read_text(encoding="utf-8")) or {})
                    .get("sandbox") or {}).get("image")
    out = ph.runs / "security" / _t.strftime("%Y%m%d-%H%M%S")
    results = scan_repo(Path(repo), out, test_image=img)
    for r in results:
        typer.echo(f"  {'OK ' if r.ok else 'FAILED'} {r.tool:10} {r.counts or '-'} {r.note}")
    typer.echo(f"details: {out}")
    with _ledger(home) as led:
        led.append("evidence.security_scan", "runner:security", ph.project_id,
                   {"tools": {r.tool: {"ok": r.ok, "counts": r.counts} for r in results}, "out": str(out)})
    raise typer.Exit(8 if any((not r.ok) or r.counts.get("secret") for r in results) else 0)


@app.command("eval")
def eval_cmd(suite: Path, traces: list[Path], since: Optional[str] = typer.Option(None, help="YYYY-MM-DD: only traces modified on/after"),
             as_json: bool = typer.Option(False, "--json")) -> None:
    """Run a deterministic eval SUITE (YAML) over recorded trace files (.jsonl). Exit 7 if any check/gate fails."""
    import datetime
    from forge.evals.kernel import load_suite, load_trace, run_suite
    files = [p for t in traces for p in (sorted(t.glob("*.jsonl")) if t.is_dir() else [t])]
    if since:
        cut = datetime.datetime.fromisoformat(since).timestamp()
        files = [f for f in files if f.stat().st_mtime >= cut]
    rep = run_suite(load_suite(suite), {f.stem: load_trace(f) for f in files})
    summary = rep.summary()
    failed = bool(rep.failures()) or any(m.get("gate_pass") is False for m in rep.metrics.values())
    if as_json:
        typer.echo(json.dumps({"suite": rep.suite, "traces": rep.traces, "summary": summary, "metrics": rep.metrics,
                               "failures": [(t, r.assertion, r.evidence) for t, r in rep.failures()]}, indent=2))
    else:
        typer.echo(f"{rep.suite}: {rep.traces} traces")
        for name, s in summary.items():
            n = s["pass"] + s["fail"]
            typer.echo(f"  {'PASS' if s['fail'] == 0 else 'FAIL'}  {name:46} {s['pass']}/{n}  (n/a {s['n/a']})  95% CI {s['wilson95']}")
        for name, m in rep.metrics.items():
            gate = "" if "gate_pass" not in m else (" PASS" if m["gate_pass"] else f" FAIL (p95 > {m['gate_p95_max']})")
            typer.echo(f"  METRIC {name}: n={m['n']} p50={m['p50']} p95={m['p95']} p99={m['p99']}{gate}")
        for t, r in rep.failures():
            typer.echo(f"    ✗ {t}: {r.assertion}: {r.evidence[:120]}")
    raise typer.Exit(7 if failed else 0)


def main() -> None:  # pragma: no cover
    app()


if __name__ == "__main__":  # pragma: no cover
    sys.exit(app())
