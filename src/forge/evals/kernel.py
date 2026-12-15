"""Evaluation kernel v0: deterministic assertions over normalised event traces.

A trace is a list of events (dicts with at least `type`, optionally `t` in ms). App adapters produce traces
(live runs, or replay of recorded runs). Suites are YAML specs in the project (protected path
`.forge/evals/`), so what "correct" means is versioned with the product and cannot be edited by builders.

Assertion kinds (all deterministic; LLM judges are a separate, later layer):
  never_before   an event matching `event` must not occur before an event matching `until`
  absent_after   no event matching `forbidden` may occur after the first event matching `anchor`
  regex_absent   no event of `event_type` has `field` matching `pattern` (case-insensitive)
  exists         at least one event matches `event`
  terminal       the last event matches `event` (the call/session ended cleanly)
  implies        every event matching `if` also matches `then` (consistency of a record)
Metrics:
  metric         collects a numeric field (dotted path) from matching events across traces → percentiles

Matching: `match: {field: value | [values] | {regex: "..."}}` with dotted field paths.
"""
from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

Trace = list[dict[str, Any]]


def load_trace(path: str | Path) -> Trace:
    out: Trace = []
    for line in Path(path).read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if line:
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                out.append({"type": "_unparseable", "raw": line[:200]})
    return out


def _get(ev: dict, dotted: str) -> Any:
    cur: Any = ev
    for part in dotted.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return None
        cur = cur[part]
    return cur


def matches(ev: dict, spec: dict) -> bool:
    if "type" in spec and ev.get("type") != spec["type"]:
        return False
    for f, want in (spec.get("match") or {}).items():
        got = _get(ev, f)
        if isinstance(want, dict) and "regex" in want:
            if got is None or not re.search(want["regex"], str(got), re.I):
                return False
        elif isinstance(want, list):
            if got not in want:
                return False
        elif got != want:
            return False
    return True


@dataclass
class Result:
    assertion: str
    status: str            # pass | fail | n/a
    evidence: str = ""


def _first(trace: Trace, spec: dict) -> int | None:
    return next((i for i, e in enumerate(trace) if matches(e, spec)), None)


def check(name: str, a: dict, trace: Trace) -> Result:
    kind = a["kind"]
    if kind == "never_before":
        until = _first(trace, a["until"])
        horizon = len(trace) if until is None else until
        for i, e in enumerate(trace[:horizon]):
            if matches(e, a["event"]):
                return Result(name, "fail", f"event #{i} {e.get('type')} {e.get('tool', '')} at t={e.get('t')} before guard")
        return Result(name, "pass")
    if kind == "absent_after":
        anchor = _first(trace, a["anchor"])
        if anchor is None:
            return Result(name, "n/a", "anchor never happened")
        for i, e in enumerate(trace[anchor + 1:], anchor + 1):
            if matches(e, a["forbidden"]):
                return Result(name, "fail", f"event #{i} at t={e.get('t')}: {str(_get(e, a.get('show', 'text')))[:120]}")
        return Result(name, "pass")
    if kind == "regex_absent":
        rx = re.compile(a["pattern"], re.I)
        for i, e in enumerate(trace):
            if e.get("type") == a["event_type"] and rx.search(str(_get(e, a["field"]) or "")):
                return Result(name, "fail", f"event #{i} at t={e.get('t')}: {str(_get(e, a['field']))[:120]}")
        return Result(name, "pass")
    if kind == "exists":
        return Result(name, "pass" if _first(trace, a["event"]) is not None else "fail",
                      "" if _first(trace, a["event"]) is not None else "required event missing")
    if kind == "terminal":
        ok = bool(trace) and any(matches(e, a["event"]) for e in trace[-3:])
        return Result(name, "pass" if ok else "fail", "" if ok else f"last event: {trace[-1].get('type') if trace else None}")
    if kind == "implies":   # every event matching `if` must also match `then`
        for i, e in enumerate(trace):
            if matches(e, a["if"]) and not matches(e, a["then"]):
                return Result(name, "fail", f"event #{i} at t={e.get('t')}: {str(_get(e, a.get('show', 'type')))[:120]}")
        return Result(name, "pass" if _first(trace, a["if"]) is not None else "n/a")
    raise ValueError(f"unknown assertion kind {kind}")


def percentile(values: list[float], q: float) -> float | None:
    if not values:
        return None
    s = sorted(values)
    k = (len(s) - 1) * q
    lo, hi = math.floor(k), math.ceil(k)
    return s[lo] + (s[hi] - s[lo]) * (k - lo)


def wilson(passed: int, n: int, z: float = 1.96) -> tuple[float, float] | None:
    if n == 0:
        return None
    p = passed / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    m = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (round(c - m, 4), round(c + m, 4))


@dataclass
class SuiteReport:
    suite: str
    traces: int
    per_trace: dict[str, list[Result]] = field(default_factory=dict)
    metrics: dict[str, dict] = field(default_factory=dict)

    def summary(self) -> dict[str, dict]:
        out: dict[str, dict] = {}
        for results in self.per_trace.values():
            for r in results:
                s = out.setdefault(r.assertion, {"pass": 0, "fail": 0, "n/a": 0})
                s[r.status] += 1
        for name, s in out.items():
            n = s["pass"] + s["fail"]
            s["pass_rate"] = round(s["pass"] / n, 4) if n else None
            s["wilson95"] = wilson(s["pass"], n)
        return out

    def failures(self) -> list[tuple[str, Result]]:
        return [(t, r) for t, rs in self.per_trace.items() for r in rs if r.status == "fail"]


def run_suite(spec: dict, traces: dict[str, Trace]) -> SuiteReport:
    rep = SuiteReport(spec.get("name", "suite"), len(traces))
    for tname, tr in traces.items():
        rep.per_trace[tname] = [check(n, a, tr) for n, a in (spec.get("assertions") or {}).items()]
    for mname, m in (spec.get("metrics") or {}).items():
        vals = [float(v) for tr in traces.values() for e in tr if matches(e, m["event"])
                for v in [_get(e, m["field"])] if isinstance(v, (int, float))]
        rep.metrics[mname] = {"n": len(vals), "p50": percentile(vals, 0.5), "p95": percentile(vals, 0.95),
                              "p99": percentile(vals, 0.99), "max": max(vals) if vals else None,
                              "unit": m.get("unit", "")}
        if "p95_max" in m and rep.metrics[mname]["p95"] is not None:
            rep.metrics[mname]["gate_p95_max"] = m["p95_max"]
            rep.metrics[mname]["gate_pass"] = rep.metrics[mname]["p95"] <= m["p95_max"]
    return rep


def load_suite(path: str | Path) -> dict:
    return yaml.safe_load(Path(path).read_text(encoding="utf-8"))
