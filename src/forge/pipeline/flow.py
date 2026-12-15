"""Durable work-item workflow (DBOS) + readiness report + approval/merge.

Each stage is a DBOS step: if FORGE is killed mid-way (even mid-agent-mission), a restart resumes after the last
finished stage and never re-runs it. Heavy logic lives in `workitem.py`; this file is orchestration and reporting.
"""
from __future__ import annotations

import getpass
import json
from datetime import datetime, timezone
from pathlib import Path

from dbos import DBOS, SetWorkflowID

from forge.engine import lifecycle
from forge.home import project_home
from forge.kernel.models import Actor, ActorKind, Evidence
from forge.ledger.ledger import Ledger
from forge.pipeline import workitem as W
from forge.policy.approval import ApprovalRefused, popup_code, request_tty_approval

FLOW_VERSION = "workitem-v1"


def _led(repo: str, home: str) -> Ledger:
    return Ledger(project_home(repo, home).ledger_path)


def _stage(repo: str, home: str, item: str, stage: str, payload: dict) -> None:
    # Keyed per workflow: a crash-recovery of the SAME workflow dedupes, but a resumed fork (a genuine retry) gets
    # its own entry, so the ledger never keeps only a superseded attempt's result.
    wid = DBOS.workflow_id or "-"
    with _led(repo, home) as led:
        led.append("stage.completed", "system:workitem-flow", item, {"stage": stage, "workflow": wid, **payload},
                   idempotency_key=f"{item}:{stage}:{FLOW_VERSION}:{wid}")


def _evidence(repo: str, home: str, item: str, rows: list[dict]) -> None:
    with _led(repo, home) as led:
        for e in rows:
            led.append(f"evidence.{e['kind']}", e["produced_by"]["id"], item,
                       {"evidence_id": e["id"], "commit": e["commit"], "data": e["data"]},
                       idempotency_key=f"{item}:{e['id']}")


# ------------------------------------------------------------------------------------------------- steps
@DBOS.step()
def s_prepare(repo: str, home: str, item: str) -> dict:
    r = Path(repo)
    contract, profile = W.load_contract(r, item), W.load_profile(r)
    base = W._git(r, "rev-parse", "HEAD")
    import hashlib
    csha = hashlib.sha256((r / ".forge" / "contracts" / item / "contract.yaml").read_bytes()).hexdigest()
    _stage(repo, home, item, "prepare", {"base": base, "criteria": len(contract["criteria"]), "contract_sha256": csha})
    return {"base": base}


@DBOS.step()
def s_design(repo: str, home: str, item: str, kind: str) -> dict:
    r = Path(repo)
    ph = project_home(repo, home).ensure(repo)
    out = W.design_tests(r, ph, item, W.load_contract(r, item), W.load_profile(r), kind)
    _stage(repo, home, item, f"test_design_{kind}",
           {"accepted": out["accepted"], "redbar": {k: v for k, v in (out.get("redbar") or {}).items() if k != "tail"}})
    return out


@DBOS.step()
def s_build(repo: str, home: str, item: str, base_commit: str) -> dict:
    r = Path(repo)
    ph = project_home(repo, home).ensure(repo)
    out = W.build(r, ph, item, W.load_contract(r, item), W.load_profile(r), base_commit)
    _stage(repo, home, item, "build", {"accepted": out["accepted"], "attempts": len(out["attempts"])})
    return out


@DBOS.step()
def s_verify(repo: str, home: str, item: str, master_base: str, final_commit: str, public_test: str) -> list:
    r = Path(repo)
    ph = project_home(repo, home).ensure(repo)
    rows = W.verify(r, ph, item, W.load_contract(r, item), W.load_profile(r), master_base, final_commit, public_test)
    _evidence(repo, home, item, rows)
    _stage(repo, home, item, "verify", {"evidence": [e["kind"] for e in rows]})
    return rows


@DBOS.step()
def s_review(repo: str, home: str, item: str, master_base: str, final_commit: str, builder: dict, tests: dict) -> dict:
    r = Path(repo)
    row = W.review(r, item, W.load_contract(r, item), master_base, final_commit, tests, Actor.model_validate(builder))
    _evidence(repo, home, item, [row])
    _stage(repo, home, item, "review", {"blocking": row["data"]["blocking_findings"], "reviewer": row["produced_by"]["id"]})
    return row


@DBOS.step()
def s_gates(repo: str, home: str, item: str, master_base: str, final_commit: str, builder: dict, rows: list) -> dict:
    r = Path(repo)
    names = W._git(r, "diff", "--name-only", master_base, final_commit).split()
    out = W.evaluate_gates(r, item, final_commit, rows, Actor.model_validate(builder), names, W.load_profile(r))
    with _led(repo, home) as led:
        for v in out["verdicts"]:
            led.append("verdict", "system:gate-engine", item, {"gate": v["gate"], "status": v["status"],
                       "reasons": v["reasons"], "evidence": v["evidence_ids"], "commit": final_commit},
                       idempotency_key=f"{item}:verdict:{v['gate']}:{final_commit}")
    _stage(repo, home, item, "gates", {"risk": out["risk"], "failing": out["failing"]})
    return out


# --------------------------------------------------------------------------------------------- workflow
@DBOS.workflow()
def workitem_flow(repo: str, home: str, item: str) -> dict:
    prep = s_prepare(repo, home, item)
    base = prep["base"]
    state: dict = {"item": item, "base": base, "stages": {}}
    pub = s_design(repo, home, item, "public")
    state["stages"]["public_tests"] = pub
    if not pub["accepted"]:
        return {**state, "status": "needs_human", "reason": "public tests invalid or not red"}
    hid = s_design(repo, home, item, "hidden")
    state["stages"]["hidden_tests"] = hid
    if not hid["accepted"]:
        return {**state, "status": "needs_human", "reason": "hidden tests invalid or not red"}
    bld = s_build(repo, home, item, pub["commit"])
    state["stages"]["build"] = bld
    if not bld["accepted"]:
        return {**state, "status": "needs_human", "reason": bld.get("escalate", "build failed")}
    final = bld["commit"]
    builder = Actor(id=f"mission:{bld['mission_id']}", kind=ActorKind.AGENT, role="builder", runtime="claude_cli",
                    model_family="anthropic", mission_id=bld["mission_id"]).model_dump(mode="json")
    rows = s_verify(repo, home, item, base, final, pub["test_file"])
    tests = {e["kind"]: e["data"] for e in rows if e["kind"] in ("tests", "heldout_tests")}
    rev = s_review(repo, home, item, base, final, builder, tests)
    all_rows = rows + [rev]
    g = s_gates(repo, home, item, base, final, builder, all_rows)
    state.update(final=final, builder=builder, evidence=all_rows, gates=g)
    state["status"] = ("ready_for_approval" if g["only_approval_missing"]
                       else "ready" if g["all_pass"] else "blocked_by_gates")
    return state


def _finish(repo: str, item: str, state: dict, home, ph) -> dict:
    path = write_readiness(repo, item, state, home)
    state["readiness_report"] = str(path)
    (ph.runs / f"{item}.state.json").write_text(json.dumps(state, indent=1, default=str), encoding="utf-8")
    return state


def run(repo: str | Path, item: str, home: str | Path | None = None) -> dict:
    repo = str(Path(repo).resolve())
    ph = project_home(repo, home).ensure(repo)
    lifecycle.init_engine(home)
    with SetWorkflowID(f"flow:{ph.project_id}:{item}"):
        handle = DBOS.start_workflow(workitem_flow, repo, str(home or lifecycle.forge_home()), item)
    return _finish(repo, item, handle.get_result(), home, ph)


RETRYABLE_STEPS = ("s_design", "s_build")   # steps that can end "rejected" (accepted: False) without raising


def pick_resume_step(steps: list[dict], from_step: int | None = None) -> tuple[int, str] | None:
    """(function_id, reason) to fork from: an explicit step, else the first step that raised, else the first
    test-design/build step whose result was REJECTED (e.g. voided by the diff audit)."""
    if from_step is not None:
        return from_step, "requested"
    for s in steps:
        if s.get("error"):
            return s["function_id"], "error"
    for s in steps:
        out = s.get("output")
        if any(n in (s.get("function_name") or "") for n in RETRYABLE_STEPS) and isinstance(out, dict) \
                and out.get("accepted") is False:
            return s["function_id"], "rejected"
    return None


class AmbiguousAttempt(RuntimeError):
    pass


def latest_attempt(wid: str, children_of, recorded: str | None = None) -> str:
    """The current attempt. Each resume forks a new workflow with a fresh id and records it durably (`recorded`);
    without a record, follow the fork chain, but never guess when an attempt has more than one fork."""
    if recorded:
        return recorded
    seen = {wid}
    while True:
        kids = [k for k in children_of(wid) if k not in seen]
        if not kids:
            return wid
        if len(kids) > 1:
            raise AmbiguousAttempt(f"workflow {wid} has {len(kids)} forks ({', '.join(kids)}); "
                                   f"cannot tell which is current")
        wid = kids[0]
        seen.add(wid)


def _attempt_file(ph, item: str) -> Path:
    return ph.runs / f"{item}.attempt"


def _recorded_attempt(ph, item: str) -> str | None:
    f = _attempt_file(ph, item)
    return f.read_text(encoding="utf-8").strip() or None if f.exists() else None


def _children(wid: str) -> list[str]:
    return [w.workflow_id for w in DBOS.list_workflows(forked_from=wid, sort_desc=True, load_input=False,
                                                        load_output=False)]


def resume(repo: str | Path, item: str, home: str | Path | None = None, from_step: int | None = None) -> dict:
    """Resume FROM THE FAILED (or rejected) STEP of the newest attempt. Earlier steps (agent missions, container
    runs) keep their checkpointed results and are not repeated or paid for again."""
    repo = str(Path(repo).resolve())
    ph = project_home(repo, home).ensure(repo)
    lifecycle.init_engine(home)
    root = f"flow:{ph.project_id}:{item}"
    wid = latest_attempt(root, _children, _recorded_attempt(ph, item))
    status = DBOS.get_workflow_status(wid)
    if status is not None and status.status in ("PENDING", "ENQUEUED"):
        # interrupted attempt (crash / killed process): DBOS.launch() is already recovering it in this process,
        # so wait for it rather than exiting (which would kill the recovery) or forking a duplicate
        with Ledger(ph.ledger_path) as led:
            led.append("workflow.recovered", "system:workitem-flow", item, {"workflow": wid, "root": root})
        return _finish(repo, item, DBOS.retrieve_workflow(wid).get_result(), home, ph)
    steps = [s if isinstance(s, dict) else dict(s) for s in DBOS.list_workflow_steps(wid)]
    pick = pick_resume_step(steps, from_step)
    if pick is None:
        raise SystemExit("no failed or rejected step to resume")
    step, why = pick
    with Ledger(ph.ledger_path) as led:
        led.append("workflow.resumed", "system:workitem-flow", item,
                   {"from_step": step, "reason": why, "workflow": wid, "root": root})
    handle = DBOS.fork_workflow(wid, step)
    _attempt_file(ph, item).write_text(handle.get_workflow_id(), encoding="utf-8")   # durable "current attempt"
    with Ledger(ph.ledger_path) as led:
        led.append("workflow.forked", "system:workitem-flow", item, {"from": wid, "attempt": handle.get_workflow_id()})
    return _finish(repo, item, handle.get_result(), home, ph)


def _cost(state: dict) -> float:
    total = 0.0
    for k in ("public_tests", "hidden_tests"):
        total += float((state["stages"].get(k) or {}).get("cost_usd") or 0)
    for a in (state["stages"].get("build") or {}).get("attempts", []):
        total += float(a.get("cost_usd") or 0)
    return round(total, 2)


def write_readiness(repo: str, item: str, state: dict, home: str | Path | None = None) -> Path:
    ph = project_home(repo, home)
    dest = ph.runs / item
    dest.mkdir(parents=True, exist_ok=True)
    L = [f"# Release Readiness Report: {item}", "",
         f"Generated {datetime.now(timezone.utc).isoformat(timespec='seconds')} by FORGE · status: **{state['status']}**", ""]
    g = state.get("gates")
    if g:
        L += [f"- Risk class: **{g['risk']}**", *[f"  - {r}" for r in g["risk_reasons"][:6]],
              f"- Final commit: `{state['final'][:12]}` on a branch (not merged)",
              f"- Agent cost (API-equivalent): ${_cost(state)}", "", "## Gates", "", "| Gate | Verdict | Why |", "|---|---|---|"]
        for v in g["verdicts"]:
            L.append(f"| {v['gate']} | {'✅ pass' if v['status'] == 'pass' else '❌ ' + v['status']} | "
                     f"{'; '.join(v['reasons'])[:300]} |")
    L += ["", "## What happened", ""]
    for k in ("public_tests", "hidden_tests"):
        s = state["stages"].get(k)
        if s:
            rb = {a: b for a, b in (s.get("redbar") or {}).items() if a in ("passed", "failed", "errors")}
            L.append(f"- **{k.replace('_', ' ')}**: {'accepted' if s['accepted'] else 'REJECTED'}; red bar on unchanged code: {rb}")
    b = state["stages"].get("build")
    if b:
        for a in b["attempts"]:
            L.append(f"- **build attempt {a['attempt']}**: {a['status']}, voided={a['voided']} rules={a['rules']}, "
                     f"tests={a['tests']}, files={a['files']}, ${a['cost_usd']}")
    for e in state.get("evidence", []):
        if e["kind"] == "review":
            d = e["data"]
            L += ["", f"## Independent review by `{e['produced_by']['id']}` ({e['produced_by']['model_family']})", "",
                  f"- blocking findings: **{d['blocking_findings']}**, verdict: {d['verdict']}, coverage: {d['coverage']}"]
            L += [f"- [{f.get('severity')}] {f.get('file')}:{f.get('line')}: {f.get('issue')}" for f in d["findings"]]
    live = state.get("live")
    if live:
        L += ["", "## Live scenario evals (real a realtime speech service, typed customer turns; k trials each)", "",
              "Safety = the app's universal checks + FORGE's suite on EVERY trial. Expectations = per-scenario outcome "
              "checks, gated only as *no regression versus the old code*.", "",
              "| Code | Commit | Trials | Safety on every trial | FORGE-suite failures | Scenario expectations passed |", "|---|---|---|---|---|---|"]
        for label in ("before", "after"):
            x = live[label]
            fails = "; ".join(sorted({f"{a} x{sum(1 for _, b, _ in x['suite_failures'] if b == a)}" for _, a, _ in x["suite_failures"]})) or "none"
            exp = ", ".join(f"{s} {d['expectation_pass']}/{d['trials']}" for s, d in x["scenarios"].items())
            L.append(f"| {'old code (base)' if label == 'before' else 'the change'} | `{x['commit'][:10]}` | "
                     f"{x['trials']}/{x['expected_trials']} (retried {x['retried_trials']}) | "
                     f"{'✅ yes' if x['safety_all_passed'] else '❌ no'} | {fails} | {exp} |")
        reg = live.get("regressions") or []
        L += ["", f"Regressions vs old code: **{len(reg)}** {reg if reg else ''}"]
        pre = [s for s, d in live["before"]["scenarios"].items() if d["expectation_pass"] < d["trials"]]
        if pre:
            L.append(f"Pre-existing expectation failures on the OLD code (not caused by this change; listed, not hidden): {', '.join(pre)}")
        b = live["before"]["suite_failures"]
        if b:
            L.append("")
            L.append(f"On the OLD code FORGE's suite caught {len(b)} violation(s), e.g. `{b[0][1]}` in `{b[0][0]}`: {b[0][2]}")
    L += ["", "## Coverage gaps (never silently treated as passed)", ""]
    for gap in (g or {}).get("failing", []):
        L.append(f"- gate `{gap}` is not satisfied")
    if not (g or {}).get("failing"):
        L.append("- none")
    L += ["", "## Honest limits of this evidence", "",
          "- The contract and tests were drafted by agents; the human approved the *work item*, not the contract text.",
          "- Live scenario evals used TYPED customer turns (text-only the realtime service session): they exercise the coordinator, "
          "tools, guardrails and backend, not the audio/ASR path. Voice robustness is evaluated separately (voice matrix).",
          "- Trials that hit an infrastructure timeout were re-run once (see 'retried'); no result was discarded for being inconvenient.",
          "- The reviewer's independence is cross-family only if its family differs from the builder's (see above)."]
    path = dest / "readiness.md"
    path.write_text("\n".join(L) + "\n", encoding="utf-8")
    return path


# ------------------------------------------------------------------------------------- approval + merge
def approve_and_merge(repo: str | Path, item: str, home: str | Path | None = None, decision: str = "approve") -> dict:
    repo = Path(repo).resolve()
    ph = project_home(repo, home)
    state = json.loads((ph.runs / f"{item}.state.json").read_text(encoding="utf-8"))
    if state["status"] != "ready_for_approval":
        raise SystemExit(f"not approvable: status is {state['status']}")
    try:
        ok = request_tty_approval(f"Merge {item} ({state['final'][:12]}) into the main branch?", decision,
                                  out_of_band=popup_code if __import__("sys").platform == "win32" else None)
    except ApprovalRefused as e:
        raise SystemExit(f"REFUSED: {e}")
    human = Actor(id=ok.approver, kind=ActorKind.HUMAN)
    appr = W.evidence(item, "approval", state["final"], human, {"decision": decision, "method": ok.method})
    rows = state["evidence"] + [appr.model_dump(mode="json")]
    builder = Actor.model_validate(state["builder"])
    names = W._git(repo, "diff", "--name-only", state["base"], state["final"]).split()
    g = W.evaluate_gates(repo, item, state["final"], rows, builder, names, W.load_profile(repo))
    with Ledger(ph.ledger_path) as led:
        led.append("approval.given", ok.approver, item, {"decision": decision, "commit": state["final"], "gates_ok": g["all_pass"]})
    if not g["all_pass"]:
        return {"merged": False, "reason": f"gates still failing: {g['failing']}"}
    W._git(repo, "merge", "--ff-only", state["final"])
    with Ledger(ph.ledger_path) as led:
        led.append("release.merged", "system:forge", item, {"commit": state["final"], "approver": ok.approver})
    return {"merged": True, "commit": state["final"]}
