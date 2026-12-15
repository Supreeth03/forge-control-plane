"""Deterministic blueprint extraction: facts read from code, with no LLM involved.

These elements are the high-trust skeleton of the System Blueprint. Agents later add synthesised elements
(purpose, invariants, decisions), but contract-like facts (routes, tools, scopes, env names, services,
tests, prompts, dependencies) always come from here, so drift on them is detected mechanically.

Generic by design: FastAPI/Starlette routes, FastMCP servers and tools, OpenAI-style function-tool schemas,
env var names (including wrapper functions like `_env("X")`), uvicorn services and ports in scripts and
systemd units, pytest tests, prompt files, Python and npm dependencies, and numeric claims in docs.
Only git-tracked, non-denied files are read (secrets, archives, logs and recordings are never opened).
"""
from __future__ import annotations

import ast
import hashlib
import json
import re
import subprocess
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from forge import __version__
from forge.policy.paths import is_read_denied, matches_any, norm

HTTP_METHODS = {"get", "post", "put", "delete", "patch", "head", "options", "websocket", "api_route", "route"}
TEST_GLOBS = ("tests/**/test_*.py", "**/tests/**/test_*.py", "**/test_*.py", "test_*.py", "**/*_test.py")
SERVICE_FILES = ("**/*.ps1", "**/*.sh", "**/*.service", "**/Dockerfile*", "**/docker-compose*.y*ml",
                 "**/Procfile", "*.ps1", "*.sh", "Dockerfile*", "docker-compose*.y*ml", "Procfile")
_UVICORN = re.compile(r"uvicorn[\"'\s,]+([\w.]+:\w+)[^\n]*?--port[\"'\s,=]+(\d{2,5})")
_MODULE_PORT = re.compile(r"[\"']([A-Za-z_][\w.]*:[A-Za-z_]\w*)[\"']\s*,?\s*[\"']?(\d{2,5})\b")
_DOC_CLAIM = re.compile(r"\b(\d{1,5})\s+(?:deterministic\s+|unit\s+|automated\s+)?tests?\b", re.I)


@dataclass
class Element:
    id: str
    kind: str
    name: str
    attrs: dict[str, Any] = field(default_factory=dict)
    anchors: list[str] = field(default_factory=list)   # "path:line"
    extractor: str = ""

    def signature(self) -> str:
        """What counts as a change: kind, name, attrs, and anchor FILES (line moves are not drift)."""
        files = sorted({a.rsplit(":", 1)[0] for a in self.anchors})
        return json.dumps([self.kind, self.name, self.attrs, files], sort_keys=True, default=str)


@dataclass
class Blueprint:
    repo: str
    commit: str
    extracted_at: str
    forge_version: str
    elements: dict[str, Element]

    def by_kind(self, kind: str) -> list[Element]:
        return sorted((e for e in self.elements.values() if e.kind == kind), key=lambda e: e.id)

    def summary(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for e in self.elements.values():
            out[e.kind] = out.get(e.kind, 0) + 1
        return dict(sorted(out.items()))

    def to_dict(self) -> dict:
        return {"meta": {"repo": self.repo, "commit": self.commit, "extracted_at": self.extracted_at,
                         "forge_version": self.forge_version, "extractor": "deterministic",
                         "summary": self.summary()},
                "elements": [e.__dict__ for e in sorted(self.elements.values(), key=lambda e: e.id)]}

    @classmethod
    def from_dict(cls, d: dict) -> "Blueprint":
        els = {e["id"]: Element(**e) for e in d.get("elements", [])}
        m = d["meta"]
        return cls(m["repo"], m["commit"], m["extracted_at"], m["forge_version"], els)


# --------------------------------------------------------------------------------------------- helpers
def _git_files(repo: Path) -> tuple[list[str], str]:
    r = subprocess.run(["git", "-C", str(repo), "ls-files"], capture_output=True, text=True, encoding="utf-8")
    if r.returncode != 0:
        raise RuntimeError("blueprint extraction requires a git repository (run forge preflight)")
    head = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    files = [norm(f) for f in r.stdout.splitlines() if f and not is_read_denied(f)]
    return files, head or "UNCOMMITTED"


def _read(repo: Path, rel: str) -> str | None:
    p = repo / rel
    try:
        if p.stat().st_size > 2_000_000:
            return None
        return p.read_text(encoding="utf-8-sig", errors="replace")  # tolerate BOMs
    except OSError:
        return None


def _const_str(node: ast.AST | None) -> str | None:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _is_os_getenv(call: ast.Call) -> bool:
    f = call.func
    if isinstance(f, ast.Attribute) and f.attr == "getenv":
        return True
    if isinstance(f, ast.Attribute) and f.attr == "get" and isinstance(f.value, ast.Attribute) and f.value.attr == "environ":
        return True
    if isinstance(f, ast.Name) and f.id == "getenv":
        return True
    return False


# ------------------------------------------------------------------------------------------ extractors
class _Extractor:
    def __init__(self, repo: Path, files: list[str]):
        self.repo, self.files = repo, files
        self.els: dict[str, Element] = {}
        self.trees: dict[str, ast.Module] = {}
        for f in files:
            if f.endswith(".py"):
                src = _read(repo, f)
                if src is None:
                    continue
                try:
                    self.trees[f] = ast.parse(src)
                except SyntaxError as e:  # never silent: an unparsed file is an explicit coverage gap
                    self.add(Element(f"extraction_gap:{f}", "extraction_gap", f,
                                     {"reason": f"SyntaxError: {e.msg}"}, [f"{f}:{e.lineno or 1}"], "parser"))

    def add(self, el: Element) -> None:
        if el.id in self.els:
            self.els[el.id].anchors.extend(a for a in el.anchors if a not in self.els[el.id].anchors)
        else:
            self.els[el.id] = el

    # routes ---------------------------------------------------------------------------------------
    def routes(self) -> None:
        for f, tree in self.trees.items():
            if matches_any(f, TEST_GLOBS):
                continue
            for node in ast.walk(tree):
                if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                for d in node.decorator_list:
                    if isinstance(d, ast.Call) and isinstance(d.func, ast.Attribute) and d.func.attr in HTTP_METHODS:
                        path = _const_str(d.args[0]) if d.args else None
                        if path and path.startswith("/"):
                            method = "WS" if d.func.attr == "websocket" else d.func.attr.upper()
                            self.add(Element(f"route:{f}:{method} {path}", "route", f"{method} {path}",
                                             {"method": method, "path": path, "handler": node.name, "module": f},
                                             [f"{f}:{node.lineno}"], "routes"))

    # MCP ------------------------------------------------------------------------------------------
    def mcp(self) -> None:
        for f, tree in self.trees.items():
            servers: dict[str, str] = {}
            for node in ast.walk(tree):
                if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
                    fn = node.value.func
                    fname = fn.id if isinstance(fn, ast.Name) else getattr(fn, "attr", None)
                    if fname == "FastMCP" and node.value.args and _const_str(node.value.args[0]):
                        sname = _const_str(node.value.args[0])
                        instr = next((_const_str(k.value) for k in node.value.keywords if k.arg == "instructions"), None)
                        for t in node.targets:
                            if isinstance(t, ast.Name):
                                servers[t.id] = sname
                        self.add(Element(f"mcp_server:{sname}", "mcp_server", sname,
                                         {"instructions": instr or "", "module": f},
                                         [f"{f}:{node.lineno}"], "mcp"))
            if not servers:
                continue
            for node in ast.walk(tree):
                if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                for d in node.decorator_list:
                    target = d.func if isinstance(d, ast.Call) else d
                    if isinstance(target, ast.Attribute) and target.attr == "tool" and isinstance(target.value, ast.Name):
                        var = target.value.id
                        sname = servers.get(var, "*shared*")
                        params = [a.arg for a in node.args.args if a.arg not in ("self", "ctx")]
                        self.add(Element(f"mcp_tool:{sname}.{node.name}", "mcp_tool", node.name,
                                         {"server": sname, "params": params},
                                         [f"{f}:{node.lineno}"], "mcp"))

    # LLM function tools -----------------------------------------------------------------------------
    def llm_tools(self) -> None:
        for f, tree in self.trees.items():
            if matches_any(f, TEST_GLOBS):
                continue
            for node in ast.walk(tree):
                if not isinstance(node, ast.Dict):
                    continue
                kv = {_const_str(k): v for k, v in zip(node.keys, node.values) if _const_str(k)}
                if _const_str(kv.get("type")) == "function" and _const_str(kv.get("name")):
                    name = _const_str(kv["name"])
                    params: list[str] = []
                    p = kv.get("parameters")
                    if isinstance(p, ast.Dict):
                        pk = {_const_str(k): v for k, v in zip(p.keys, p.values) if _const_str(k)}
                        props = pk.get("properties")
                        if isinstance(props, ast.Dict):
                            params = sorted(s for k in props.keys if (s := _const_str(k)))
                    self.add(Element(f"llm_tool:{name}", "llm_tool", name, {"params": params},
                                     [f"{f}:{node.lineno}"], "llm_tools"))

    # env names --------------------------------------------------------------------------------------
    def env(self) -> None:
        wrappers: set[str] = set()
        for tree in self.trees.values():
            for node in ast.walk(tree):
                if isinstance(node, ast.FunctionDef) and node.args.args:
                    first = node.args.args[0].arg
                    for sub in ast.walk(node):
                        if isinstance(sub, ast.Call) and _is_os_getenv(sub) and sub.args and \
                                isinstance(sub.args[0], ast.Name) and sub.args[0].id == first:
                            wrappers.add(node.name)
        for f, tree in self.trees.items():
            for node in ast.walk(tree):
                name = None
                if isinstance(node, ast.Call):
                    if _is_os_getenv(node) or (isinstance(node.func, ast.Name) and node.func.id in wrappers):
                        name = _const_str(node.args[0]) if node.args else None
                elif isinstance(node, ast.Subscript) and isinstance(node.value, ast.Attribute) and node.value.attr == "environ":
                    name = _const_str(node.slice)
                if name and re.fullmatch(r"[A-Z][A-Z0-9_]{1,80}", name):
                    self.add(Element(f"env:{name}", "env", name, {}, [f"{f}:{node.lineno}"], "env"))
        for f in self.files:
            if f.endswith((".env.example", ".env.sample", ".env.template")):
                for i, line in enumerate((_read(self.repo, f) or "").splitlines(), 1):
                    m = re.match(r"\s*([A-Z][A-Z0-9_]+)\s*=", line)
                    if m:
                        self.add(Element(f"env:{m.group(1)}", "env", m.group(1), {}, [f"{f}:{i}"], "env"))

    # services ---------------------------------------------------------------------------------------
    def services(self) -> None:
        for f in self.files:
            if not matches_any(f, SERVICE_FILES):
                continue
            text = _read(self.repo, f) or ""
            for i, line in enumerate(text.splitlines(), 1):
                for rx in (_UVICORN, _MODULE_PORT):
                    for m in rx.finditer(line):
                        module, port = m.group(1), int(m.group(2))
                        if not (80 <= port <= 65535):
                            continue
                        el = self.els.get(f"service:{module}")
                        if el and port not in el.attrs["ports"]:
                            el.attrs["ports"] = sorted(el.attrs["ports"] + [port])
                        self.add(Element(f"service:{module}", "service", module, {"ports": [port]},
                                         [f"{f}:{i}"], "services"))

    # tests ------------------------------------------------------------------------------------------
    def tests(self) -> None:
        for f, tree in self.trees.items():
            if not matches_any(f, TEST_GLOBS):
                continue
            n, parametrized = 0, 0
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test"):
                    n += 1
                    if any("parametrize" in ast.unparse(d) for d in node.decorator_list):
                        parametrized += 1
            if n:
                self.add(Element(f"tests:{f}", "tests", f, {"functions": n, "parametrized": parametrized},
                                 [f"{f}:1"], "tests"))

    # prompts ----------------------------------------------------------------------------------------
    def prompts(self) -> None:
        for f in self.files:
            if re.search(r"(^|/)prompts?/", f) and f.endswith((".md", ".txt", ".jinja", ".j2", ".prompty", ".yaml")):
                text = _read(self.repo, f) or ""
                self.add(Element(f"prompt:{f}", "prompt", f,
                                 {"sha256": hashlib.sha256(text.encode()).hexdigest()[:16], "chars": len(text)},
                                 [f"{f}:1"], "prompts"))

    # dependencies -----------------------------------------------------------------------------------
    def deps(self) -> None:
        for f in self.files:
            name = Path(f).name.lower()
            text = _read(self.repo, f)
            if not text:
                continue
            if name.startswith("requirements") and name.endswith(".txt"):
                for i, line in enumerate(text.splitlines(), 1):
                    s = line.split("#", 1)[0].strip()
                    m = re.match(r"([A-Za-z0-9][A-Za-z0-9._\-\[\]]*)\s*(.*)", s)
                    if s and not s.startswith("-") and m:
                        pkg = re.sub(r"\[.*\]", "", m.group(1)).lower()
                        self.add(Element(f"dep:pypi:{pkg}", "dependency", pkg,
                                         {"ecosystem": "pypi", "spec": m.group(2).strip(), "pinned": "==" in s},
                                         [f"{f}:{i}"], "deps"))
            elif name == "package.json":
                try:
                    data = json.loads(text)
                except json.JSONDecodeError:
                    continue
                for sect in ("dependencies", "devDependencies"):
                    for pkg, spec in data.get(sect, {}).items():
                        self.add(Element(f"dep:npm:{pkg}", "dependency", pkg,
                                         {"ecosystem": "npm", "spec": spec, "dev": sect == "devDependencies",
                                          "pinned": bool(re.fullmatch(r"\d+\.\d+\.\d+", spec))},
                                         [f"{f}:1"], "deps"))

    # doc claims -------------------------------------------------------------------------------------
    def doc_claims(self) -> None:
        for f in self.files:
            if not f.endswith(".md"):
                continue
            for i, line in enumerate((_read(self.repo, f) or "").splitlines(), 1):
                for m in _DOC_CLAIM.finditer(line):
                    self.add(Element(f"doc_claim:{f}:{i}:{m.group(1)}", "doc_claim", f"{m.group(1)} tests",
                                     {"claims_tests": int(m.group(1)), "text": line.strip()[:160]},
                                     [f"{f}:{i}"], "doc_claims"))


def extract(repo: str | Path) -> Blueprint:
    repo = Path(repo).resolve()
    files, commit = _git_files(repo)
    x = _Extractor(repo, files)
    for step in (x.routes, x.mcp, x.llm_tools, x.env, x.services, x.tests, x.prompts, x.deps, x.doc_claims):
        step()
    return Blueprint(str(repo), commit, datetime.now(timezone.utc).isoformat(), __version__, x.els)
