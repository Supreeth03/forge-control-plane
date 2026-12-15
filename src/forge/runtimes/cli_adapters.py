"""Headless CLI adapters: Claude Code, OpenAI Codex CLI, GitHub Copilot CLI.

Each adapter translates a Mission into the agent's own permission vocabulary, as defence in depth. The
authoritative checks are FORGE's: worktree isolation (no secrets checked out), post-mission diff audit, and
gates over evidence.
"""
from __future__ import annotations

import json
import os
import shutil
import time
from pathlib import Path

from forge.procs import run_tree
from forge.runtimes.base import Mission, MissionResult, RuntimeCaps

_SECRET_ENV_PREFIXES = ("AZURE_", "AWS_", "GOOGLE_", "GITHUB_TOKEN", "GH_TOKEN", "OPENAI_API", "STRIPE_")


def exe(name: str) -> str:
    """Resolve a CLI to its full path. On Windows npm-installed tools are `.CMD` shims that CreateProcess
    cannot start by bare name."""
    return shutil.which(name) or name


def agent_env() -> dict[str, str]:
    """Environment for agent processes: cloud/app credentials stripped (agents never get app secrets)."""
    env = dict(os.environ)
    for k in list(env):
        if k.startswith(_SECRET_ENV_PREFIXES):
            env.pop(k)
    env["FORGE_AGENT"] = "1"
    return env


def _write(log_dir: Path, name: str, text: str) -> Path:
    log_dir.mkdir(parents=True, exist_ok=True)
    p = log_dir / name
    p.write_text(text, encoding="utf-8")
    return p


class ClaudeCodeCLI:
    caps = RuntimeCaps("claude_cli", "anthropic", edits_files=True, native_permissions=True, sandbox="workspace",
                       structured_output=True)

    def __init__(self, binary: str = "claude", model: str | None = None):
        # FORGE_CLAUDE_MODEL pins the model for every Claude mission (used to give benchmark arms the same model)
        self.binary, self.model = binary, model or os.environ.get("FORGE_CLAUDE_MODEL") or None

    def available(self) -> tuple[bool, str]:
        path = shutil.which(self.binary)
        return (bool(path), path or "claude CLI not found on PATH")

    def command(self, mission: Mission) -> list[str]:
        edit = mission.role in ("builder", "test_designer")
        allowed = ["Read", "Glob", "Grep"] + (["Edit", "Write"] if edit else [])
        for c in mission.shell_allow:   # Claude Code uses its PowerShell tool on Windows, Bash elsewhere
            allowed += [f"Bash({c}:*)", f"PowerShell({c}:*)"]
        denied = ["WebFetch", "WebSearch", "Read(**/.env)", "Read(**/.env.*)", "Read(**/*.zip)",
                  "Read(**/logs/**)", "Read(**/recordings/**)", "Edit(.forge/**)", "Write(.forge/**)",
                  "Edit(.github/**)", "Write(.github/**)"]
        cmd = [exe(self.binary), "-p", "--output-format", "json", "--no-session-persistence",
               "--max-turns", str(mission.budget.max_turns),
               "--permission-mode", "acceptEdits" if edit else "default",
               "--allowedTools", *allowed, "--disallowedTools", *denied]
        if self.model:
            cmd += ["--model", self.model]
        return cmd

    def run(self, mission: Mission, workdir: Path, log_dir: Path) -> MissionResult:
        ok, why = self.available()
        if not ok:
            return MissionResult("unavailable", error=why)
        t0 = time.time()
        r = run_tree(self.command(mission), cwd=workdir, env=agent_env(), input_text=mission.brief(),
                     timeout_s=mission.budget.wall_clock_s)
        raw = _write(log_dir, f"{mission.id}.claude.json", r.stdout or "")
        if r.stderr.strip():
            _write(log_dir, f"{mission.id}.claude.stderr.txt", r.stderr)
        if r.timed_out:
            return MissionResult("timeout", duration_s=time.time() - t0, raw_path=raw, error="wall-clock budget exceeded")
        try:
            data = json.loads((r.stdout or "").strip().splitlines()[-1]) if r.stdout.strip() else {}
        except json.JSONDecodeError:
            data = {}
        status = "error" if (r.returncode != 0 or data.get("is_error")) else "completed"
        return MissionResult(status, summary=str(data.get("result", ""))[:4000], cost_usd=data.get("total_cost_usd"),
                             turns=data.get("num_turns"), duration_s=time.time() - t0, raw_path=raw,
                             error="" if status == "completed" else (r.stderr[-800:] or str(data)[:800]))


class CodexCLI:
    """OpenAI Codex CLI (`codex exec`). Requires `codex login` (ChatGPT account) by the human, once."""
    caps = RuntimeCaps("codex_cli", "openai", edits_files=True, native_permissions=True, sandbox="os",
                       structured_output=True)

    def __init__(self, binary: str = "codex"):
        self.binary = binary

    def available(self) -> tuple[bool, str]:
        path = shutil.which(self.binary)
        if not path:
            return False, "codex CLI not installed (npm i -g @openai/codex)"
        r = run_tree([path, "login", "status"], timeout_s=30)
        if r.returncode != 0:
            return False, "codex CLI installed but not logged in (run `codex login` once)"
        return True, path

    def command(self, mission: Mission) -> list[str]:
        sandbox = "workspace-write" if mission.role in ("builder", "test_designer") else "read-only"
        return [exe(self.binary), "exec", "--json", "--sandbox", sandbox, "--skip-git-repo-check", "-"]

    def run(self, mission: Mission, workdir: Path, log_dir: Path) -> MissionResult:
        ok, why = self.available()
        if not ok:
            return MissionResult("unavailable", error=why)
        t0 = time.time()
        r = run_tree(self.command(mission), cwd=workdir, env=agent_env(), input_text=mission.brief(),
                     timeout_s=mission.budget.wall_clock_s)
        raw = _write(log_dir, f"{mission.id}.codex.jsonl", r.stdout or "")
        if r.timed_out:
            return MissionResult("timeout", duration_s=time.time() - t0, raw_path=raw)
        last = ""
        for line in (r.stdout or "").splitlines():
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue
            msg = ev.get("msg") or ev.get("item") or {}
            if isinstance(msg, dict) and msg.get("type") in ("agent_message", "assistant_message"):
                last = msg.get("message") or msg.get("text") or last
        return MissionResult("completed" if r.returncode == 0 else "error", summary=last[:4000],
                             duration_s=time.time() - t0, raw_path=raw, error=r.stderr[-800:] if r.returncode else "")


class CopilotCLI:
    """GitHub Copilot CLI programmatic mode: `copilot -p … -s --no-ask-user --allow-tool …`."""
    caps = RuntimeCaps("copilot_cli", "configurable", edits_files=True, native_permissions=True, sandbox="none",
                       structured_output=False)

    def __init__(self, binary: str = "copilot", model_family: str = "configurable"):
        self.binary = binary
        self.caps = RuntimeCaps("copilot_cli", model_family, True, True, "none", False)

    def available(self) -> tuple[bool, str]:
        path = shutil.which(self.binary)
        return (bool(path), path or "copilot CLI not installed")

    def command(self, mission: Mission) -> list[str]:
        cmd = [exe(self.binary), "-p", mission.brief(), "-s", "--no-ask-user"]
        if mission.role in ("builder", "test_designer"):
            cmd += ["--allow-tool", "write"]
        for c in mission.shell_allow:
            cmd += ["--allow-tool", f"shell({c.split()[0]}:*)"]
        return cmd

    def run(self, mission: Mission, workdir: Path, log_dir: Path) -> MissionResult:
        ok, why = self.available()
        if not ok:
            return MissionResult("unavailable", error=why)
        t0 = time.time()
        r = run_tree(self.command(mission), cwd=workdir, env=agent_env(), timeout_s=mission.budget.wall_clock_s)
        raw = _write(log_dir, f"{mission.id}.copilot.txt", (r.stdout or "") + "\n" + (r.stderr or ""))
        if r.timed_out:
            return MissionResult("timeout", duration_s=time.time() - t0, raw_path=raw)
        return MissionResult("completed" if r.returncode == 0 else "error", summary=(r.stdout or "")[-4000:],
                             duration_s=time.time() - t0, raw_path=raw)


def ask_text(runtime: str, prompt: str, timeout_s: int = 900) -> tuple[str, str]:
    """One read-only question to a model through its CLI, with all context INLINE in `prompt` (reviewers do not
    get the workspace). Returns (text, error)."""
    import tempfile
    if runtime == "codex_cli":
        ok, why = CodexCLI().available()
        if not ok:
            return "", why
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "last.txt"
            try:
                r = run_tree([exe("codex"), "exec", "--sandbox", "read-only", "--skip-git-repo-check", "--ephemeral",
                              "-o", str(out), "-"], cwd=td, env=agent_env(), input_text=prompt, timeout_s=timeout_s)
            except OSError as e:           # could not even start: report it as an error, never crash the workflow
                return "", f"could not start codex: {e}"
            text = out.read_text(encoding="utf-8", errors="replace") if out.exists() else ""
            return text, ("" if r.returncode == 0 else r.stderr[-300:])
    if runtime == "claude_cli":
        try:
            r = run_tree([exe("claude"), "-p", "--tools", "", "--no-session-persistence", "--output-format", "json"],
                         env=agent_env(), input_text=prompt, timeout_s=timeout_s)
        except OSError as e:
            return "", f"could not start claude: {e}"
        try:
            return str(json.loads((r.stdout or "").strip().splitlines()[-1]).get("result", "")), ""
        except (json.JSONDecodeError, IndexError):
            return "", r.stderr[-300:] or "unparseable output"
    return "", f"unknown runtime {runtime}"


RUNTIMES = {"claude_cli": ClaudeCodeCLI, "codex_cli": CodexCLI, "copilot_cli": CopilotCLI}
