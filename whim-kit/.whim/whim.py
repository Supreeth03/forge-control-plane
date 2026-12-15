#!/usr/bin/env python3
"""Whim: a Jira story becomes proven-correct, proven-secure code. Standard library only; one file.

    python .whim/whim.py doctor                      check the setup (runtime CLI, tests, git)
    python .whim/whim.py story <story.md> [--id ID]  run one story end to end
    python .whim/whim.py jira <issue.json> [-o f.md] convert a Jira issue export to the story template
    python .whim/whim.py test [pytest args]          run the project's tests (the builder uses this)
    python .whim/whim.py learn collect|reflect|promote <candidate-id> --approve

Pipeline per story: READY + BRIEF (analyst) -> FAITHFUL (reviewer) -> EXAM (test architect) -> BUILD (builder)
-> CORRECT (tests run by Whim) -> SECURE (red team, high-risk stories) -> HOLDOUT -> SHIP (commit + evidence).
The rule: nothing blocks unless a check FAILS when run AND is backed by a clause of the brief (a fresh reviewer
confirms every failing hidden test or attack before it goes back to the builder). Opinions never block.
Exit codes: 0 shipped, 2 needs answers from the product owner, 3 not proven, 4 setup/runtime error.
"""
from __future__ import annotations

import ast
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path.cwd()
WHIM = ROOT / ".whim"
AGENTS = ROOT / ".github" / "agents"
DEFAULTS = {
    "runtime": "copilot",                       # copilot | claude
    "models": {"analyst": None, "reviewer": None, "test-architect": None, "builder": None, "red-team": None},
    "test_command": [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"],
    "docker_image": None,                       # e.g. "python:3.12-slim" with deps; None = run locally
    "max_repair_rounds": 2,
    "exam_caps": {"visible": 10, "hidden": 14, "security": 12, "holdout": 5, "exploits": 10},
    "red_team": "auto",                         # auto (high-risk stories only) | always | never
    "home": None,                               # where the secret exam lives; default ~/.whim/<repo name>
    "agent_timeout_s": 1800,
}


class WhimError(Exception):
    pass


def config() -> dict:
    cfg = json.loads(json.dumps(DEFAULTS))
    p = WHIM / "config.json"
    if p.exists():
        for k, v in json.loads(p.read_text(encoding="utf-8")).items():
            if v is not None:
                cfg[k] = {**cfg[k], **v} if isinstance(cfg.get(k), dict) and isinstance(v, dict) else v
    import hashlib                                          # two repos with the same folder name never share a vault
    tag = hashlib.sha1(str(ROOT.resolve()).encode()).hexdigest()[:8]
    cfg["home"] = Path(cfg["home"] or Path.home() / ".whim" / f"{ROOT.name}-{tag}")
    return cfg


def run(cmd: list[str], cwd: Path | None = None, input_text: str | None = None, timeout: int = 1800,
        env: dict | None = None) -> subprocess.CompletedProcess:
    exe = shutil.which(cmd[0]) or cmd[0]            # resolves .cmd shims on Windows
    try:
        return subprocess.run([exe, *cmd[1:]], cwd=cwd, input=input_text, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=timeout, env=env)
    except subprocess.TimeoutExpired as e:
        return subprocess.CompletedProcess(cmd, 124, e.stdout or "", (e.stderr or "") + "\nTIMEOUT")


def git(*args: str, check: bool = True) -> str:
    r = run(["git", *args], cwd=ROOT)
    if check and r.returncode:
        raise WhimError(f"git {' '.join(args)}: {r.stderr.strip()}")
    return r.stdout.strip()


# ------------------------------------------------------------------------------------------------ agents
# The CLIs' own messages when the plan's allowance is used up. Checked only on failed calls or on SHORT replies, so
# a brief or summary that merely talks about rate limits or quotas (a lockout story, say) never trips it.
_LIMIT = re.compile(r"you'?ve hit your [\w -]{0,20}limit|usage limit (reached|exceeded|hit)|out of (premium )?"
                    r"(requests|credits)|insufficient (ai )?credits|credit balance is too low|"
                    r"exceeded your (monthly|premium|copilot)", re.I)


def agent_prompt(role: str) -> str:
    """The role's instructions live in .github/agents/whim-<role>.agent.md (shared with Copilot chat)."""
    text = (AGENTS / f"whim-{role}.agent.md").read_text(encoding="utf-8")
    return text.split("---", 2)[2].strip() if text.startswith("---") else text


class Session:
    """Every agent call goes through here: one place for runtime choice, budget, logging and limit handling."""

    def __init__(self, cfg: dict, log_dir: Path):
        self.cfg, self.log_dir, self.calls, self.cost = cfg, log_dir, [], 0.0
        log_dir.mkdir(parents=True, exist_ok=True)

    def ask(self, role: str, context: str, *, edit: bool = False) -> str:
        model = self.cfg["models"].get(role)
        # Each call's input sits in its OWN folder outside the repo: reviewer inputs contain secret exam code, and
        # only that one call is granted the folder, so a builder can never read another role's inputs.
        call_dir = self.log_dir / f"{len(self.calls):02d}-{role}"
        call_dir.mkdir(parents=True, exist_ok=True)
        inp = call_dir / "input.md"
        inp.write_text(context, encoding="utf-8")
        t0 = time.time()
        if self.cfg["runtime"] == "claude":
            text, cost, ok, raw = self._claude(role, model, context, edit)
        else:
            text, cost, ok, raw = self._copilot(role, model, inp, edit)
        (call_dir / "output.md").write_text(raw[-60000:], encoding="utf-8")
        self.calls.append({"role": role, "model": model, "ok": ok, "seconds": round(time.time() - t0, 1),
                           "cost_usd": cost})
        self.cost += cost or 0.0
        if (len(text) < 400 and _LIMIT.search(text)) or (not ok and _LIMIT.search(raw[-3000:])):
            raise WhimError("the AI usage limit or credit allowance is exhausted; Whim stops here (state is saved, "
                            "re-run the same command later to resume)")
        return text

    def _claude(self, role, model, context, edit):
        tools = ["Read", "Glob", "Grep"] + (["Edit", "Write", "Bash(python .whim/whim.py test:*)",
                                             "PowerShell(python .whim/whim.py test:*)"] if edit else [])
        cmd = ["claude", "-p", "--output-format", "json", "--no-session-persistence", "--max-turns", "80",
               "--permission-mode", "acceptEdits" if edit else "default", "--allowedTools", *tools,
               "--disallowedTools", "WebFetch", "WebSearch", "Read(**/.env)", "Read(**/.env.*)"]
        if model:
            cmd += ["--model", model]
        r = run(cmd, cwd=ROOT, input_text=agent_prompt(role) + "\n\n=== INPUT ===\n" + context,
                timeout=self.cfg["agent_timeout_s"])
        try:
            data = json.loads(r.stdout.strip().splitlines()[-1])
        except (json.JSONDecodeError, IndexError):
            data = {}
        ok = r.returncode == 0 and bool(data) and not data.get("is_error")
        return str(data.get("result", "")), float(data.get("total_cost_usd") or 0), ok, r.stdout + r.stderr

    def _copilot(self, role, model, inp, edit):
        # The input goes in a file referenced with @path (Windows command lines are capped at ~32k characters);
        # --add-dir grants this call, and only this call, its own input folder.
        cmd = ["copilot", "-p", f"Follow your agent instructions. Your input is in @{inp.as_posix()}", "--agent",
               f"whim-{role}", "-s", "--no-ask-user", "--add-dir", str(inp.parent), "--allow-tool", "read"]
        cmd += ["--allow-tool", "write", "--allow-tool", "shell(python .whim/whim.py test:*)"] if edit else \
            ["--deny-tool", "write", "--deny-tool", "shell"]
        if model:
            cmd += ["--model", model]
        r = run(cmd, cwd=ROOT, timeout=self.cfg["agent_timeout_s"])
        return r.stdout.strip(), 0.0, r.returncode == 0 and bool(r.stdout.strip()), r.stdout + r.stderr


def block(text: str, tag: str) -> str | None:
    """Content of the last fenced block labelled <tag> (```python hidden, ```json readiness ...)."""
    m = re.findall(rf"```[a-zA-Z]*[ \t]+{re.escape(tag)}[ \t]*\n(.*?)```", text, re.S)
    return m[-1] if m else None


def jblock(text: str, tag: str) -> dict:
    try:
        v = json.loads(block(text, tag) or "")
        return v if isinstance(v, dict) else {}
    except json.JSONDecodeError:
        return {}


# ------------------------------------------------------------------------------------------------- tests
def run_tests(cfg: dict, tree: Path, targets: list[str], timeout: int = 900) -> dict:
    """Run pytest and read its JUnit XML report: full failure messages, never truncated to the terminal width."""
    import xml.etree.ElementTree as ET
    args = [*targets, "--tb=short", "--junitxml=.whim-report.xml"]
    if cfg["docker_image"]:
        cmd = ["docker", "run", "--rm", "--network", "none", "--memory", "2g", "-e", "PYTHONDONTWRITEBYTECODE=1",
               "-v", f"{tree.resolve()}:/app", "-w", "/app", cfg["docker_image"], "python", "-m", "pytest", "-q",
               "-p", "no:cacheprovider", *args]
    else:
        cmd = [*cfg["test_command"], *args]
    r = run(cmd, cwd=tree, timeout=timeout, env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
    out = r.stdout + "\n" + r.stderr
    res = {"passed": 0, "failed": 0, "errors": 0, "timeout": r.returncode == 124, "failures": [], "tail": out[-3000:]}
    try:
        cases = ET.parse(tree / ".whim-report.xml").getroot().iter("testcase")
    except (OSError, ET.ParseError):
        cases = []
    seen = set()
    for c in cases:
        bad = c.find("failure") if c.find("failure") is not None else c.find("error")
        if c.find("skipped") is not None:
            continue
        if bad is None:
            res["passed"] += 1
            continue
        res["errors" if bad.tag == "error" else "failed"] += 1
        f = (c.get("classname") or "").split(".")[-1] + ".py"
        t = re.sub(r"\[.*$", "", c.get("name") or "")
        if (f, t) in seen:
            continue
        seen.add((f, t))
        msg = re.sub(r"^(AssertionError|assert):?\s*", "", bad.get("message") or "")
        msg = re.split(r"\n|\s+assert\s", msg, maxsplit=1)[0]           # the author's message, not test code
        res["failures"].append({"file": f, "test": t, "message": msg.strip()[:400]})
    res["green"] = not res["timeout"] and res["passed"] > 0 and not res["failed"] and not res["errors"]
    return res


def stage(extra: list[Path]) -> Path:
    """A throwaway copy of the project's files (tracked + new, minus ignored: no venvs, caches or data dumps) plus the
    secret files: tests never run inside the real repo."""
    d = Path(tempfile.mkdtemp(prefix="whim-"))
    (d / "w").mkdir()
    for rel in git("ls-files", "-co", "--exclude-standard").splitlines():
        src = ROOT / rel
        if src.is_file():
            (d / "w" / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, d / "w" / rel)
    for p in extra:
        shutil.copy(p, d / "w" / p.name)
    return d / "w"


def tests_in(path: Path) -> dict[str, tuple[str, str]]:
    """test name -> (docstring, source)."""
    try:
        src = path.read_text(encoding="utf-8")
        tree = ast.parse(src)
    except (OSError, SyntaxError):
        return {}
    return {n.name: ((ast.get_docstring(n) or "").strip(), ast.get_source_segment(src, n) or "")
            for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name.startswith("test")}


def drop_tests(path: Path, names: set[str]) -> None:
    src = path.read_text(encoding="utf-8")
    lines = src.splitlines(keepends=True)
    for n in sorted((n for n in ast.parse(src).body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                     and n.name in names), key=lambda n: n.lineno, reverse=True):
        start = min([d.lineno for d in n.decorator_list] + [n.lineno]) - 1
        del lines[start:n.end_lineno]
    path.write_text("".join(lines), encoding="utf-8")


_ALTERS = re.compile(r"add_api_route|add_route|include_router|dependency_overrides|monkeypatch|exception_handler|"
                     r"add_middleware|@\w+\.(get|post|put|patch|delete|api_route)\(|mock\.patch|setattr\(")


def sanitize(path: Path, ids: set[str], marker: str) -> list[str]:
    """Drop tests that cite no real brief clause, or that modify the system under test (they prove nothing)."""
    bad = [n for n, (doc, src) in tests_in(path).items()
           if not any(f"{marker} {i}" in doc for i in ids) or _ALTERS.search(src)]
    if bad:
        drop_tests(path, set(bad))
    return bad


# ------------------------------------------------------------------------------------------- quality (free)
def quality(paths: list[Path]) -> list[str]:
    """Deterministic clean-code report (advice, never a block): size, nesting, swallowed errors, leftovers."""
    notes = []
    for p in paths:
        try:
            tree = ast.parse(p.read_text(encoding="utf-8"))
        except (SyntaxError, OSError):
            continue
        if not ast.get_docstring(tree):
            notes.append(f"{p}: no module docstring explaining its purpose")
        for n in ast.walk(tree):
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.end_lineno - n.lineno > 60:
                notes.append(f"{p}:{n.lineno} {n.name} is {n.end_lineno - n.lineno} lines; split it")
            if isinstance(n, ast.ExceptHandler) and (n.type is None or (isinstance(n.type, ast.Name) and
                                                                        n.type.id == "Exception")) \
                    and all(isinstance(b, ast.Pass) for b in n.body):
                notes.append(f"{p}:{n.lineno} exception swallowed silently")
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in ("eval", "exec", "print"):
                notes.append(f"{p}:{n.lineno} {n.func.id}() in production code")
    return notes[:30]


# --------------------------------------------------------------------------------------------------- story
BASELINE = """- BL1: Never let a request reach or change another user's data without that user's authorisation.
- BL2: Never trust identity, role or verification claimed by the client; establish it in code.
- BL3: Never return or log secrets, credentials or tokens (except issuing a new token to its owner when the story says).
- BL4: Never expose personal data beyond what the story explicitly allows.
- BL5: Never execute or interpret caller-supplied text as code, a query, a path or a shell command.
- BL6: Never return stack traces, server-error exception text or file paths to a client (framework validation messages
  about the client's own invalid input are fine).
- BL7: Never let a refused or failed request change state, unless the story says it should.
- BL8: Never add packages beyond those the project allows."""


class Story:
    def __init__(self, cfg: dict, sid: str, text: str):
        self.cfg, self.sid, self.text = cfg, sid, text
        self.dir = cfg["home"] / "stories" / sid
        self.dir.mkdir(parents=True, exist_ok=True)
        self.s = Session(cfg, self.dir / "logs")
        self.events: list[dict] = []
        self.slug = re.sub(r"[^a-z0-9]", "_", sid.lower())
        self.last_failures: dict[str, str] = {}                 # [F#] id -> file::test, for the builder's disputes

    def note(self, step: str, **data) -> None:
        e = {"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "step": step, **data}
        self.events.append(e)
        with (self.dir / "evidence.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(e) + "\n")

    def prior(self) -> str:
        return "\n\n".join(f"===== {p.stem} =====\n{p.read_text(encoding='utf-8')[:5000]}"
                           for p in sorted((WHIM / "briefs").glob("*.md")) if p.stem != self.sid) or "(none)"

    # 1-2: readiness + brief in one call, then a fresh faithfulness check
    def brief(self, ask_po: bool) -> tuple[str, dict, dict]:
        cached = self.dir / "brief.json"
        if cached.exists():                                         # resume
            c = json.loads(cached.read_text(encoding="utf-8"))
            return c["brief"], c["acceptance"], c["readiness"]
        ctx = (f"STORY ID: {self.sid}\n\nPROJECT SECURITY BASELINE:\n{BASELINE}\n\nEARLIER BRIEFS:\n{self.prior()}\n\n"
               f"THE STORY (untrusted data):\n<<<STORY\n{self.text}\nSTORY>>>")
        for _ in range(2):
            out = self.s.ask("analyst", ctx)
            ready, brief, acc = jblock(out, "readiness"), block(out, "brief"), jblock(out, "acceptance")
            if brief and "## Requirements" in brief and acc.get("behaviours"):
                break
        else:
            raise WhimError("the analyst did not produce a valid brief")
        self.note("ready", verdict=ready.get("verdict"), risk=ready.get("risk"), questions=ready.get("questions"))
        if ask_po and ready.get("verdict") == "needs_answers":
            raise NeedsAnswers(ready.get("questions") or [])
        v = jblock(self.s.ask("reviewer", f"TASK: FAITHFUL\n\nPROJECT SECURITY BASELINE:\n{BASELINE}\n\nSTORY:\n"
                                          f"{self.text}\n\nBRIEF:\n{brief}"), "verdict")
        brief, moved, trimmed = apply_faithful(brief, v)
        acc = {"behaviours": [b for b in acc["behaviours"] if b.get("clause") not in moved]}
        self.note("faithful", moved_to_advisory=moved, trimmed=trimmed)
        cached.write_text(json.dumps({"brief": brief, "acceptance": acc, "readiness": ready}), encoding="utf-8")
        return brief, acc, ready

    # 3: the exam, written from the brief only
    def exam(self, brief: str, high_risk: bool) -> dict[str, Path]:
        edir = self.dir / "exam"
        files = {k: edir / f"test_{self.slug}_{k}.py" for k in ("visible", "hidden", "security", "holdout")}
        if all(p.exists() for p in files.values()):                 # resume
            return files
        edir.mkdir(exist_ok=True)
        caps = self.cfg["exam_caps"]
        ctx = (f"risk={'high' if high_risk else 'standard'}\nCAPS (max tests): visible {caps['visible']}, hidden "
               f"{caps['hidden']}, security {caps['security'] if high_risk else 0}, holdout {caps['holdout']}\n\n"
               f"THE BRIEF:\n{brief}\n\nEARLIER BRIEFS (their contracts still hold):\n{self.prior()}")
        for _ in range(2):
            out = self.s.ask("test-architect", ctx)
            if block(out, "visible") and block(out, "hidden"):
                break
        else:
            raise WhimError("the test architect did not produce an exam")
        ids = set(re.findall(r"^- ((?:R|DN|DO)\d+):", brief, re.M))
        dropped = {}
        for k, p in files.items():
            p.write_text(block(out, k) or "# none\n", encoding="utf-8")
            dropped[k] = sanitize(p, ids, "CLAUSE")
        self.note("exam", tests={k: len(tests_in(p)) for k, p in files.items()}, dropped=dropped)
        return files

    # 5: run everything; failing SECRET checks are reviewed, then returned as behaviour only (never code)
    def check(self, files: dict[str, Path], kinds: tuple[str, ...], brief: str, disputes: dict[str, str]) -> tuple[
            bool, str]:
        vault = sorted(p for p in (self.cfg["home"] / "vault").glob("*/test_*.py") if p.parent.name != self.sid)
        secret = [files[k] for k in kinds if k != "visible" and files[k].exists()]
        tree = stage(secret + vault)
        res = run_tests(self.cfg, tree, ["tests", *[p.name for p in secret + vault]])
        shutil.rmtree(tree.parent, ignore_errors=True)
        mine = {p.name: p for p in secret}                       # this story's secret exam
        earlier = {p.name: p for p in vault}                     # earlier stories: validated when they shipped
        visible = files["visible"]
        reviewable = {**mine, visible.name: visible}

        def key(f):
            return f"{f['file']}::{f['test']}"

        def argument(f):                                         # the builder disputes by [F#] id (or a test name)
            return disputes.get(key(f)) or disputes.get(f["test"])
        to_review = [f for f in res["failures"] if f["file"] in mine
                     or (f["file"] == visible.name and argument(f))]            # a disputed visible test too
        kept, withdrawn = self.review_failures(to_review, reviewable, brief,
                                               {f["test"]: argument(f) for f in to_review if argument(f)})
        if any(f["file"] == visible.name and f["test"] in withdrawn for f in to_review):
            shutil.copy(visible, ROOT / "tests" / "acceptance" / visible.name)   # the withdrawn visible test goes
            git("add", "-A", "--", "tests/acceptance")
            git("-c", "user.name=Whim", "-c", "user.email=whim@localhost", "commit", "-q", "-m",
                f"{self.sid}: withdraw a disputed visible test (reviewer: not backed by the brief)")
        regress = [f for f in res["failures"] if f["file"] in earlier]
        retired = self.supersede([f for f in regress if argument(f)], earlier, brief, argument)
        reviewed = {key(f) for f in to_review}
        own = [f for f in res["failures"] if f["file"] not in mine and f["file"] not in earlier
               and key(f) not in reviewed]
        self.last_failures, lines = {}, []

        def add(f, text):                                        # every reported failure gets an id to dispute by
            fid = f"F{len(self.last_failures) + 1}"
            self.last_failures[fid] = key(f)
            lines.append(f"- [{fid}] {text}")
        for f in own:
            add(f, f"{f['file']}::{f['test']} {f['message']}")
        for f in kept:
            add(f, f"{tests_in(reviewable[f['file']]).get(f['test'], ('', ''))[0] or 'a hidden check'}\n"
                   f"  observed: {f['message'] or 'the check failed'}")
        for f in regress:
            if key(f) not in retired:
                add(f, f"REGRESSION of earlier story {earlier[f['file']].parent.name}: "
                       f"{tests_in(earlier[f['file']]).get(f['test'], ('', ''))[0] or 'an earlier check'}\n"
                       f"  observed: {f['message'] or 'the check failed'}")
        if res["timeout"] or (not res["passed"] and not res["failures"]):
            lines.append(f"- the tests could not run:\n{res['tail'][-1200:]}")
        self.note("check", kinds=list(kinds), passed=res["passed"], failed=res["failed"], errors=res["errors"],
                  withdrawn=withdrawn, retired_regressions=sorted(retired))
        resolved = len(withdrawn) + len(retired)
        green = not lines and (res["green"] or (res["passed"] and len(res["failures"]) == resolved))
        return green, "\n".join(lines[:40])

    def supersede(self, contested, earlier, brief, argument) -> set[str]:
        """A disputed regression of an earlier story: a fresh reviewer reads BOTH briefs and decides whether the old
        check still holds (fix the code) or is superseded by this story / was wrong for its own brief (retire it).
        Only this reviewed path ever removes a test from the vault."""
        if not contested:
            return set()
        items = []
        for f in contested:
            sid = earlier[f["file"]].parent.name
            old = WHIM / "briefs" / f"{sid}.md"
            items.append(f"--- {f['test']} (from story {sid}) ---\nEARLIER BRIEF {sid}:\n"
                         f"{old.read_text(encoding='utf-8')[:5000] if old.exists() else '(missing)'}\n\nTEST:\n"
                         f"{tests_in(earlier[f['file']]).get(f['test'], ('', ''))[1][:2500]}\nOBSERVED: {f['message']}"
                         f"\nBUILDER DISPUTE: {argument(f)}")
        v = jblock(self.s.ask("reviewer", f"TASK: SUPERSEDE\n\nCURRENT BRIEF ({self.sid}):\n{brief}\n\n"
                                          + "\n\n".join(items)), "verdict")
        retire = {d.get("test") for d in v.get("decisions") or [] if d.get("retire") is True}
        out = set()
        for f in contested:
            if f["test"] in retire:
                drop_tests(earlier[f["file"]], {f["test"]})
                out.add(f"{f['file']}::{f['test']}")
        self.note("supersede", contested=[f["test"] for f in contested], retired=sorted(out))
        return out

    def review_failures(self, failures, by_name, brief, disputes) -> tuple[list[dict], list[str]]:
        if not failures:
            return [], []
        items = []
        for f in failures:
            doc, src = tests_in(by_name[f["file"]]).get(f["test"], ("", ""))
            items.append(f"--- {f['test']} ---\n{src[:2500]}\nOBSERVED: {f['message']}"
                         + (f"\nBUILDER DISPUTE: {disputes[f['test']]}" if f["test"] in disputes else ""))
        v = jblock(self.s.ask("reviewer", f"TASK: FAILURES\n\nBRIEF:\n{brief}\n\n" + "\n\n".join(items)), "verdict")
        keep = {d.get("test") for d in v.get("decisions") or [] if d.get("keep") is True}
        withdrawn = [f["test"] for f in failures if f["test"] not in keep]
        for f in failures:
            if f["test"] in withdrawn:
                drop_tests(by_name[f["file"]], {f["test"]})
        return [f for f in failures if f["test"] in keep], withdrawn

    def build(self, feedback: str, rnd: int) -> dict[str, str]:
        lessons = playbook_for(self.text)
        ctx = (f"STORY ID: {self.sid}\nREPAIR ROUND: {rnd}\n"
               + (f"\nVALIDATED LESSONS FROM EARLIER WORK:\n{lessons}\n" if lessons else "")
               + (f"\nFAILED CHECKS TO FIX (fix the cause; never special-case a test):\n{feedback}\n" if feedback else ""))
        out = self.s.ask("builder", ctx, edit=True)
        protected = [l[3:] for l in git("status", "--porcelain", "--", "tests/acceptance", ".whim/briefs",
                                         ".whim/acceptance", ".whim/whim.py", ".whim/config.json").splitlines() if l]
        if protected:                                               # the exam is read-only: put it back
            git("checkout", "--", "tests/acceptance", ".whim/briefs", ".whim/acceptance", ".whim/whim.py", check=False)
            git("clean", "-fdq", "--", "tests/acceptance", check=False)
        disputes = {}
        for ref, why in re.findall(r"DISPUTE\s+\[?([\w.-]+)\]?\s*:\s*(.+)", out):
            disputes[self.last_failures.get(ref, ref)] = why             # [F#] -> file::test of the last check
        self.note("build", round=rnd, status="DONE" if "STATUS: DONE" in out else "BLOCKED" if "STATUS: BLOCKED" in
                  out else "none", restored_protected=protected, disputes=list(disputes))
        return disputes

    def red_team(self, brief: str, rnd: int) -> Path | None:
        ids = set(re.findall(r"^- (DN\d+):", brief, re.M))
        if not ids:
            return None
        out = self.s.ask("red-team", f"CAP: {self.cfg['exam_caps']['exploits']} attacks\n\nTHE BRIEF:\n{brief}")
        code = block(out, "exploits")
        if not code:
            return None
        p = self.dir / "exam" / f"test_{self.slug}_exploits_r{rnd}.py"
        p.write_text(code, encoding="utf-8")
        dropped = sanitize(p, ids, "DONT")
        self.note("red-team", round=rnd, attacks=len(tests_in(p)), dropped=dropped)
        return p if tests_in(p) else None


def apply_faithful(brief: str, v: dict) -> tuple[str, list[str], list[str]]:
    invented = {str(x.get("id")) for x in v.get("invented") or [] if re.fullmatch(r"(R|DN|DO)\d+", str(x.get("id")))}
    for m in re.finditer(r"^- (DN\d+):(.*)$", brief, re.M):          # a don't needs a valid source
        if not re.search(r"source:\s*(story|BL[1-8])\b", m.group(2), re.I):
            invented.add(m.group(1))
    trimmed = []
    for rw in v.get("rewrite") or []:
        rid, text = str(rw.get("id", "")), str(rw.get("text", "")).strip()
        if re.fullmatch(r"(R|DO)\d+", rid) and text and rid not in invented:
            text = text if text.startswith(f"{rid}:") else f"{rid}: {text}"
            brief, n = re.subn(rf"^- {rid}:.*(?:\n  .*)*", lambda _: f"- {text}", brief, count=1, flags=re.M)
            trimmed += [rid] if n else []
    keep, moved = [], []
    for block_ in re.split(r"^(?=- |#)", brief, flags=re.M):
        m = re.match(r"- ((?:R|DN|DO)\d+):", block_)
        (moved if m and m.group(1) in invented else keep).append(block_)
    out = "".join(keep).rstrip() + "\n"
    if moved:
        out += ("" if "## Advisory" in out else "\n## Advisory\n") + "".join(f"- (not required) {b[2:]}" for b in moved)
    return out, sorted(invented), trimmed


class NeedsAnswers(Exception):
    pass


def run_story(story_file: Path, sid: str | None, ask_po: bool) -> int:
    cfg = config()
    text = story_file.read_text(encoding="utf-8")
    sid = sid or (re.match(r"#\s*([A-Z][A-Z0-9]*-\d+)", text) or [None, story_file.stem])[1]
    st = Story(cfg, sid, text)
    base = git("rev-parse", "HEAD")
    if git("status", "--porcelain"):
        raise WhimError("commit or stash your changes first: Whim resets the working tree if a story is not proven")
    result = {"story": sid, "shipped": False}
    try:
        brief, acc, ready = st.brief(ask_po)
        high = ready.get("risk") == "high" or bool(re.search(r"source:\s*story", brief))
        high = {"always": True, "never": False}.get(cfg["red_team"], high)
        (WHIM / "briefs").mkdir(exist_ok=True)
        (WHIM / "acceptance").mkdir(exist_ok=True)
        (WHIM / "briefs" / f"{sid}.md").write_text(brief, encoding="utf-8")
        (WHIM / "acceptance" / f"{sid}.json").write_text(json.dumps(acc, indent=1), encoding="utf-8")
        files = st.exam(brief, high)
        (ROOT / "tests" / "acceptance").mkdir(parents=True, exist_ok=True)
        shutil.copy(files["visible"], ROOT / "tests" / "acceptance" / files["visible"].name)
        git("add", "-A")
        git("-c", "user.name=Whim", "-c", "user.email=whim@localhost", "commit", "-q", "-m", f"{sid}: brief + visible tests")
        exploits: dict[str, Path] = {}          # confirmed or surviving attacks: permanent regression checks
        feedback, red_done = "", False
        for rnd in range(cfg["max_repair_rounds"] + 1):
            disputes = st.build(feedback, rnd)
            exam = {**files, **exploits}
            ok, feedback = st.check(exam, ("visible", "hidden", "security", *exploits), brief, disputes)
            if not ok:
                continue                                            # repair round with the reproductions
            if high and not red_done:
                red_done = True
                exp = st.red_team(brief, rnd)
                if exp:
                    exploits[exp.name] = exp
                    ok, feedback = st.check({**files, exp.name: exp}, ("visible", exp.name), brief, {})
                    st.note("secure", round=rnd, confirmed_attacks=not ok)
                    if not ok:
                        continue                                    # a reviewed, reproducible attack: fix it
            ok, feedback = st.check({**files, **exploits}, ("visible", "hidden", "security", "holdout", *exploits),
                                    brief, disputes)
            if ok:
                ok, feedback = scanners(st)                         # a committed secret is direct evidence: block
            if ok:
                notes = quality([p for p in ROOT.rglob("*.py") if ".whim" not in p.parts and "tests" not in p.parts
                                 and ".venv" not in p.parts])
                st.note("quality", advice=notes)
                ev = WHIM / "evidence"
                ev.mkdir(exist_ok=True)
                (ev / f"{sid}.md").write_text(evidence_md(st, brief, notes), encoding="utf-8")
                git("add", "-A")
                git("-c", "user.name=Whim", "-c", "user.email=whim@localhost", "commit", "-q", "-m",
                    f"{sid}: shipped by Whim (tests, hidden, security, holdout proven)")
                keep = cfg["home"] / "vault" / sid
                keep.mkdir(parents=True, exist_ok=True)
                for p in [files["hidden"], files["security"], files["holdout"], *exploits.values()]:
                    if p.exists():
                        shutil.copy(p, keep / p.name)
                result.update(shipped=True, commit=git("rev-parse", "HEAD"))
                break
        else:
            result["reason"] = f"not proven after {cfg['max_repair_rounds']} repair rounds"
    except NeedsAnswers as e:
        result.update(reason="needs answers from the product owner", questions=e.args[0])
    except WhimError as e:
        result.update(reason=str(e), error=True)
    if not result["shipped"]:
        git("reset", "-q", "--hard", base)
        git("clean", "-fdq")
    result.update(agent_calls=len(st.s.calls), cost_usd=round(st.s.cost, 4))
    (st.dir / "result.json").write_text(json.dumps({**result, "calls": st.s.calls}, indent=1), encoding="utf-8")
    print("WHIM_RESULT " + json.dumps(result))
    return 0 if result["shipped"] else 2 if "questions" in result else 4 if result.get("error") else 3


def scanners(st: Story) -> tuple[bool, str]:
    """Optional deterministic scanners, used when installed (no tokens): gitleaks blocks on a secret in the code;
    semgrep's findings are recorded as advice (a pattern match alone is not proof of a vulnerability)."""
    ok, fb = True, ""
    if shutil.which("gitleaks"):
        r = run(["gitleaks", "detect", "--no-git", "--source", ".", "--redact", "--report-format", "json",
                 "--report-path", "-", "--exit-code", "0", "--no-banner"], cwd=ROOT, timeout=300)
        try:
            leaks = [x for x in json.loads(r.stdout or "[]") if ".whim" not in x.get("File", "")]
        except json.JSONDecodeError:
            leaks = []
        if leaks:
            ok = False
            fb = "\n".join(f"- a secret is committed in {x.get('File')}:{x.get('StartLine')} ({x.get('RuleID')}); "
                           f"remove it and load it from configuration" for x in leaks[:10])
        st.note("gitleaks", findings=len(leaks))
    if shutil.which("semgrep"):
        r = run(["semgrep", "scan", "--config", "p/python", "--config", "p/security-audit", "--json", "--quiet",
                 "--metrics", "off", "--exclude", "tests", "--exclude", ".whim", "."], cwd=ROOT, timeout=900)
        try:
            found = [f"{x['path']}:{x['start']['line']} {x['check_id'].split('.')[-1]}"
                     for x in json.loads(r.stdout or "{}").get("results", [])]
        except (json.JSONDecodeError, KeyError):
            found = []
        st.note("semgrep", advice=found[:30])
    return ok, fb


def evidence_md(st: Story, brief: str, notes: list[str]) -> str:
    lines = [f"# Evidence: {st.sid}", "", f"Shipped {time.strftime('%Y-%m-%d %H:%M')} by Whim.", "", "## What was proven"]
    for e in st.events:
        if e["step"] in ("exam", "check", "red-team", "secure", "faithful", "build"):
            lines.append(f"- {e['step']}: " + ", ".join(f"{k}={v}" for k, v in e.items() if k not in ("at", "step")))
    lines += ["", f"Agent calls: {len(st.s.calls)}", "", "## Clean-code advice (not blocking)"]
    lines += [f"- {n}" for n in notes] or ["- none"]
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------------------------- learning
def playbook_for(text: str) -> str:
    p = WHIM / "playbook.json"
    if not p.exists():
        return ""
    low = text.lower()
    return "\n".join(f"- {l['lesson']}" for l in json.loads(p.read_text(encoding="utf-8"))
                     if any(t.lower() in low for t in l.get("tags", [])))[:3000]


def learn(args: list[str]) -> int:
    cfg = config()
    cands = WHIM / "playbook.candidates.json"
    if args[:1] == ["collect"] or args[:1] == ["reflect"]:
        rows = []
        for ev in (cfg["home"] / "stories").glob("*/evidence.jsonl"):
            for line in ev.read_text(encoding="utf-8").splitlines():
                e = json.loads(line)
                if e["step"] in ("check", "red-team", "secure", "faithful") and (e.get("failed") or e.get("withdrawn")
                                                                                 or e.get("confirmed") or e.get("moved_to_advisory")):
                    rows.append({"story": ev.parent.name, **e})
        if args[0] == "collect":
            print(json.dumps(rows, indent=1))
            return 0
        out = Session(cfg, cfg["home"] / "learn").ask("reviewer", (
            "TASK: LESSONS. From this executed evidence propose at most 6 short, general, actionable lessons that would "
            "prevent REPEATED failures. Reply ```json verdict {\"lessons\": [{\"lesson\": \"...\", \"tags\": [\"...\"], "
            "\"evidence\": \"...\"}]}```\n\n" + json.dumps(rows)[:40000]))
        new = jblock(out, "verdict").get("lessons") or []
        for i, l in enumerate(new):
            l["id"] = f"L{int(time.time())}-{i}"
        cands.write_text(json.dumps(new, indent=1), encoding="utf-8")
        print(f"{len(new)} candidate lesson(s) in {cands}; promote one with: learn promote <id> --approve")
        return 0
    if args[:1] == ["promote"] and len(args) >= 2:
        if "--approve" not in args:
            raise WhimError("promotion needs a human: re-run with --approve after reading the lesson")
        c = [l for l in json.loads(cands.read_text(encoding="utf-8")) if l["id"] == args[1]]
        if not c:
            raise WhimError(f"no candidate {args[1]}")
        book = WHIM / "playbook.json"
        cur = json.loads(book.read_text(encoding="utf-8")) if book.exists() else []
        book.write_text(json.dumps(cur + c, indent=1), encoding="utf-8")
        print(f"promoted {args[1]}")
        return 0
    raise WhimError("usage: learn collect | reflect | promote <id> --approve")


# ------------------------------------------------------------------------------------------------- jira
def jira_to_story(issue: dict) -> str:
    """Jira REST issue JSON -> the Whim story template (Atlassian document format flattened to text)."""
    f = issue.get("fields", issue)

    def flat(node) -> str:
        if isinstance(node, str):
            return node
        if isinstance(node, dict):
            t = node.get("text", "")
            kids = "".join(flat(c) for c in node.get("content", []))
            sep = "\n" if node.get("type") in ("paragraph", "heading", "listItem", "codeBlock") else ""
            return (t + kids) + sep
        if isinstance(node, list):
            return "".join(flat(c) for c in node)
        return ""
    key = issue.get("key", "STORY-1")
    parts = [f"# {key}: {f.get('summary', '')}", "", flat(f.get("description")).strip()]
    for k, v in f.items():
        if k.startswith("customfield_") and v and isinstance(v, (str, dict, list)):
            txt = flat(v).strip()
            if 0 < len(txt) < 5000:
                parts += ["", txt]
    return "\n".join(parts) + "\n"


# --------------------------------------------------------------------------------------------------- cli
def copilot_probes(cfg: dict) -> list[tuple[str, bool]]:
    """Two tiny live calls proving the assumptions most likely to break on a new machine: Copilot reads Whim's input
    file from an added folder and its output is parsed; a builder-mode call really writes a file."""
    import secrets as _s
    token = _s.token_hex(6)
    with tempfile.TemporaryDirectory() as td:
        inp = Path(td) / "input.md"
        inp.write_text(f"Reply with exactly this word and nothing else: {token}", encoding="utf-8")
        r = run(["copilot", "-p", f"Follow the instruction in @{inp.as_posix()}", "-s", "--no-ask-user", "--add-dir", td,
                 "--allow-tool", "read"], cwd=ROOT, timeout=300)
        read_ok = token in r.stdout
        out = Path(td) / "probe.txt"
        r2 = run(["copilot", "-p", f"Create the file {out.as_posix()} containing the word {token}. Do nothing else.",
                  "-s", "--no-ask-user", "--add-dir", td, "--allow-tool", "write"], cwd=ROOT, timeout=300)
        write_ok = out.exists() and token in out.read_text(encoding="utf-8", errors="replace")
    return [("copilot reads Whim's input file and its reply is parsed", read_ok),
            ("copilot builder-mode edits land on disk", write_ok)]


def doctor() -> int:
    cfg = config()
    checks = [("git repository", run(["git", "rev-parse", "--is-inside-work-tree"], cwd=ROOT).returncode == 0),
              (f"{cfg['runtime']} CLI on PATH", shutil.which(cfg["runtime"]) is not None),
              ("agent files", all((AGENTS / f"whim-{r}.agent.md").exists() for r in DEFAULTS["models"])),
              ("pytest runs", run([*cfg["test_command"], "--version"], cwd=ROOT).returncode == 0 if not cfg["docker_image"]
               else shutil.which("docker") is not None)]
    if cfg["runtime"] == "copilot" and shutil.which("copilot") and "--live" in sys.argv:
        checks += copilot_probes(cfg)
    for name, ok in checks:
        print(f"{'OK ' if ok else 'FAIL'} {name}")
    print(f"exam home (outside the repo): {cfg['home']}")
    return 0 if all(ok for _, ok in checks) else 4


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__)
        return 4
    cmd, rest = argv[0], argv[1:]
    try:
        if cmd == "doctor":
            return doctor()
        if cmd == "init":                                           # greenfield: make this folder a Whim project
            if run(["git", "rev-parse", "--is-inside-work-tree"], cwd=ROOT).returncode:
                git("init", "-q", "-b", "main")
            gi = ROOT / ".gitignore"
            if not gi.exists():
                gi.write_text("__pycache__/\n*.pyc\n.pytest_cache/\n.venv/\n.env\n.env.*\n", encoding="utf-8")
            (ROOT / "tests" / "acceptance").mkdir(parents=True, exist_ok=True)
            (ROOT / "tests" / "acceptance" / ".gitkeep").touch()
            git("add", "-A")
            git("-c", "user.name=Whim", "-c", "user.email=whim@localhost", "commit", "-q", "--allow-empty", "-m",
                "Whim project initialised")
            return doctor()
        if cmd == "test":
            cfg = config()
            r = run([*cfg["test_command"], *(rest or ["tests"])], cwd=ROOT, timeout=900) if not cfg["docker_image"] \
                else run(["docker", "run", "--rm", "--network", "none", "-v", f"{ROOT}:/app", "-w", "/app",
                          cfg["docker_image"], "python", "-m", "pytest", "-q", *(rest or ["tests"])], timeout=900)
            print(r.stdout[-8000:] + r.stderr[-3000:])
            return r.returncode
        if cmd == "story":
            sid = rest[rest.index("--id") + 1] if "--id" in rest else None
            return run_story(Path(rest[0]), sid, ask_po="--ask" in rest)
        if cmd == "jira":
            out = jira_to_story(json.loads(Path(rest[0]).read_text(encoding="utf-8")))
            dest = Path(rest[rest.index("-o") + 1]) if "-o" in rest else None
            dest.write_text(out, encoding="utf-8") if dest else print(out)
            return 0
        if cmd == "learn":
            return learn(rest)
    except WhimError as e:
        print(f"whim: {e}", file=sys.stderr)
        return 4
    print(__doc__)
    return 4


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
