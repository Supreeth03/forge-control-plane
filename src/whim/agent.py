"""The ONE way Whim talks to a coding agent (Claude Code today; Copilot CLI later behind the same function).

Every role (analyst, test architect, builder, red team) goes through `run_agent`, so usage-limit handling, cost
accounting and logging are identical everywhere. A usage-limit reply arrives as a NORMAL exit with text like
"You've hit your 5-hour limit", so it is detected in the reply text, not only on errors, and the call waits and
retries instead of being mistaken for an answer.
"""
from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path

from forge.procs import run_tree
from forge.runtimes.cli_adapters import agent_env, exe

MODEL = os.environ.get("WHIM_MODEL", "sonnet")
_LIMIT = re.compile(r"hit your .{0,20}limit|usage limit|limit reached|rate limit|credit balance", re.I)


@dataclass
class AgentResult:
    ok: bool
    text: str = ""
    cost_usd: float = 0.0
    turns: int = 0
    models: list[str] = field(default_factory=list)
    error: str = ""
    seconds: float = 0.0


class UsageLimit(RuntimeError):
    pass


def _parse(stdout: str) -> dict:
    try:
        return json.loads((stdout or "").strip().splitlines()[-1])
    except (json.JSONDecodeError, IndexError):
        return {}


def run_agent(prompt: str, cwd: Path, *, log: Path, tools: list[str] | None = None, edit: bool = False,
              max_turns: int = 40, timeout_s: int = 1800, wait_on_limit: bool = True) -> AgentResult:
    """Run one headless agent session. `tools=None` -> no tools at all (pure text answer)."""
    cmd = [exe("claude"), "-p", "--output-format", "json", "--no-session-persistence", "--model", MODEL,
           "--max-turns", str(max_turns)]
    if tools is None:
        cmd += ["--tools", ""]
    else:
        cmd += ["--permission-mode", "acceptEdits" if edit else "default", "--allowedTools", *tools,
                "--disallowedTools", "WebFetch", "WebSearch", "Read(**/.env)", "Read(**/.env.*)"]
    log.parent.mkdir(parents=True, exist_ok=True)
    while True:
        t0 = time.time()
        r = run_tree(cmd, cwd=cwd, env=agent_env(), input_text=prompt, timeout_s=timeout_s)
        data = _parse(r.stdout)
        text = str(data.get("result", ""))
        with log.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "rc": r.returncode, "timed_out": r.timed_out,
                                 "cost": data.get("total_cost_usd"), "turns": data.get("num_turns"),
                                 "result": text[-4000:], "stderr": (r.stderr or "")[-1500:]}) + "\n")
        if _LIMIT.search(text) or _LIMIT.search(r.stderr or ""):
            if not wait_on_limit:
                raise UsageLimit(text[:200] or (r.stderr or "")[:200])
            wait_for_usage(log)
            continue
        ok = r.returncode == 0 and not r.timed_out and bool(data) and not data.get("is_error")
        return AgentResult(ok, text, float(data.get("total_cost_usd") or 0.0), int(data.get("num_turns") or 0),
                           sorted((data.get("modelUsage") or {}).keys()),
                           "" if ok else ("timeout" if r.timed_out else (r.stderr or text)[-600:]),
                           round(time.time() - t0, 1))


def wait_for_usage(log: Path, poll_s: int = 900) -> None:
    """Block until a one-word request succeeds again (the subscription window has reset)."""
    while True:
        with log.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "waiting": "usage limit"}) + "\n")
        time.sleep(poll_s)
        r = run_tree([exe("claude"), "-p", "--model", MODEL, "--output-format", "json", "--no-session-persistence",
                      "--tools", ""], env=agent_env(), input_text="Reply with the single word: ok", timeout_s=120)
        d = _parse(r.stdout)
        if d and not d.get("is_error") and not _LIMIT.search(str(d.get("result", ""))):
            return


def fenced(text: str, tag: str) -> str | None:
    """Content of the LAST ```<lang> <tag> ... ``` block (e.g. ```python file=visible)."""
    m = re.findall(rf"```[a-zA-Z]*[ \t]+{re.escape(tag)}[ \t]*\n(.*?)```", text, re.S)
    return m[-1] if m else None


def json_block(text: str) -> dict | None:
    m = re.findall(r"```json\s*\n(.*?)```", text, re.S)
    raw = m[-1] if m else text[text.find("{"): text.rfind("}") + 1]
    try:
        v = json.loads(raw)
        return v if isinstance(v, dict) else None
    except (json.JSONDecodeError, ValueError):
        return None
