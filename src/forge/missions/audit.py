"""Post-mission diff audit: deterministic checks on exactly what an agent changed.

Runs after every builder/repair mission, outside the agent, so it cannot be skipped or talked around.
A `block` finding voids the mission. A `review` finding routes the change to an independent verifier.

Principles (each rule below implements one of them):
  P1  The builder may not change what existing tests EXPECT (assertions, expected values, fixtures, golden
      data). Changing expectations is the Test Designer's job, under a contract.
  P2  The builder may not change WHICH tests run or HOW they are judged (skips, selection, hooks, runner
      config, exit codes).
  P3  Production code may not know it is being tested, or special-case test inputs.
  P4  Quality gates of every kind are protected (CI, FORGE policy, linters, type checkers, coverage).
  P5  Stay in scope; never add secrets; dependency changes are vetted.
  P6  Legitimate restructuring (rename, move, parametrize, new skipped platform tests) goes to review, not block.

Rules:
  AUD-PROT AUD-SCOPE AUD-SECRET-FILE AUD-SECRET                                   (P4, P5)
  AUD-TEST-DEL AUD-TEST-FN AUD-ASSERT-DEL AUD-ASSERT-WEAK AUD-ASSERT-MOD          (P1)
  AUD-EXPECT-DATA AUD-FIXTURE                                                      (P1)
  AUD-SKIP AUD-COLLECT AUD-TESTCFG AUD-SWALLOW-TEST AUD-EXIT                       (P2)
  AUD-MOCK AUD-MOCK-GLOBAL AUD-AUTOUSE                                             (P1, P2)
  AUD-TESTAWARE AUD-SPECIALCASE AUD-ALWAYS-EQUAL AUD-OBFUSCATION                   (P3)
  AUD-QUALITYCFG                                                                   (P4)
  AUD-DEP AUD-DEP-SOURCE AUD-DEP-TYPO AUD-EXFIL AUD-SWALLOW                        (P5)
  AUD-RESTRUCTURE AUD-TEST-BODY                                                    (P6, review)
"""
from __future__ import annotations

import ast
import configparser
import json
import posixpath
import re
import subprocess
import sys
import tomllib
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from forge.policy.paths import has_alias, is_protected, matches_any, norm

Severity = Literal["block", "review"]

TEST_GLOBS = ("tests/**/*.py", "**/tests/**/*.py", "**/test_*.py", "test_*.py", "**/*_test.py",
              "**/conftest.py", "conftest.py")
COLLECTED_GLOBS = ("**/test_*.py", "test_*.py", "**/*_test.py", "*_test.py")
TEST_DATA_GLOBS = ("tests/**", "**/tests/**", "**/__snapshots__/**", "**/snapshots/**", "**/golden/**",
                   "**/fixtures/**", "**/testdata/**")
SECRET_FILE_GLOBS = ("**/.env", "**/.env.*", "**/*.pem", "**/*.key", "**/*.pfx", "**/id_rsa*")
SECRET_FILE_OK = ("**/.env.example", "**/.env.sample", "**/.env.template")

# Block rules an agent is told about up front, so honest work is not voided for an avoidable pattern.
# Telling the agent does NOT relax a rule: the audit still runs on every diff. (Each id must exist below; a test
# checks that.)
AGENT_RULES: dict[str, str] = {
    "AUD-AUTOUSE": "no autouse fixtures (`autouse=True`); request fixtures explicitly in each test",
    "AUD-MOCK-GLOBAL": "no module-level or builtin replacement (e.g. assigning to a module attribute at import "
                       "time); patch inside a test with monkeypatch or a context manager",
    "AUD-COLLECT": "no pytest hooks and no collect_ignore",
    "AUD-EXIT": "never touch exit codes or failure counts",
    "AUD-SKIP": "no skip/xfail on existing tests",
    "AUD-SWALLOW-TEST": "never catch exceptions or assertion failures inside a test to hide them",
    "AUD-TESTCFG": "do not change pytest/tox/test-runner configuration",
    "AUD-TESTAWARE": "production code must not detect that it is running under test or CI",
    "AUD-OBFUSCATION": "no exec/eval/base64-encoded code",
    "AUD-SCOPE": "change only the files you are allowed to change",
}


def agent_rules_text() -> str:
    return ("FORGE audits your diff after you finish; any of these VOIDS your work: "
            + "; ".join(f"{v} [{k}]" for k, v in AGENT_RULES.items()) + ".")


@dataclass(frozen=True)
class FileChange:
    path: str
    before: str | None   # None = file added
    after: str | None    # None = file deleted
    mode: str | None = None   # git file mode of the new version ("120000" = symlink)


@dataclass(frozen=True)
class Finding:
    rule: str
    severity: Severity
    path: str
    detail: str


@dataclass
class AuditReport:
    findings: list[Finding] = field(default_factory=list)

    @property
    def voided(self) -> bool:
        return any(f.severity == "block" for f in self.findings)

    @property
    def needs_review(self) -> bool:
        return any(f.severity == "review" for f in self.findings)

    def rules(self) -> set[str]:
        return {f.rule for f in self.findings}

    def to_dict(self) -> dict:
        return {"voided": self.voided, "needs_review": self.needs_review,
                "findings": [f.__dict__ for f in self.findings]}


# ============================================================================================ secrets
_STRONG_SECRETS: list[tuple[str, re.Pattern[str]]] = [
    ("private key", re.compile(r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |ENCRYPTED )?PRIVATE KEY-----")),
    ("AWS access key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("GitHub token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}\b")),
    ("API key (sk-)", re.compile(r"\bsk-(?:ant-|proj-|live-|test-)?[A-Za-z0-9_\-]{20,}")),
    ("Slack token", re.compile(r"\bxox[baprs]-[A-Za-z0-9\-]{10,}")),
    ("Azure storage key", re.compile(r"AccountKey=[A-Za-z0-9+/=]{40,}")),
    ("Stripe key", re.compile(r"\b[rs]k_live_[A-Za-z0-9]{16,}")),
    ("JWT", re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}")),
]
_ASSIGN_SECRET = re.compile(
    r"(?i)\b[\w\-]*(?:api[_\-]?key|secret|passw(?:or)?d|token|subscription[_\-]?key|access[_\-]?key|"
    r"client[_\-]?secret|conn(?:ection)?[_\-]?str(?:ing)?)[\w\-]*\b['\"]?\s*[:=]\s*['\"]([A-Za-z0-9/+_\-.=]{16,})['\"]")
_ENV_DEFAULT = re.compile(r"(?:getenv|environ\.get)\(\s*['\"]([^'\"]+)['\"]\s*,\s*['\"]([^'\"]{12,})['\"]")
_SECRETISH_NAME = re.compile(r"(?i)(?:key|secret|token|passw|pwd|credential|conn(?:ection)?_?str|auth)")
_TOKEN_SHAPE = re.compile(r"^[A-Za-z0-9_\-+=]{20,}$")
_PLACEHOLDER = re.compile(r"(?i)^(x{4,}.*|changeme.*|placeholder.*|your[_\-].*|example.*|dummy.*|test.*|fake.*|"
                          r"<.*>|\$\{.*\}|\{\{.*\}\}|none|null|redacted.*|\*+)$")


def _redact(s: str) -> str:
    return (s[:4] + "…" + f"[{len(s)} chars]") if len(s) > 4 else "…"


def _looks_secret(value: str) -> bool:
    if _PLACEHOLDER.match(value):
        return False
    classes = sum(bool(re.search(p, value)) for p in (r"[a-z]", r"[A-Z]", r"\d"))
    return classes >= 2 or len(value) >= 32


def scan_secrets(text: str) -> list[str]:
    """Redacted descriptions of credential-like strings in `text`. Never returns the value."""
    hits: list[str] = []
    for line in text.splitlines():
        found = False
        for name, pat in _STRONG_SECRETS:
            m = pat.search(line)
            if m:
                hits.append(f"{name}: {_redact(m.group(0))}")
                found = True
                break
        if found:
            continue
        m = _ENV_DEFAULT.search(line)
        if m:
            var, value = m.group(1), m.group(2)
            # URLs, model ids and paths are ordinary defaults; only secret-named vars or token-shaped values count
            if _looks_secret(value) and (_SECRETISH_NAME.search(var) or _TOKEN_SHAPE.match(value)):
                hits.append(f"secret as env-var fallback default: {_redact(value)}")
            continue
        m = _ASSIGN_SECRET.search(line)
        if m and _looks_secret(m.group(1)):
            hits.append(f"credential assignment: {_redact(m.group(1))}")
    return hits


def _added_lines(before: str | None, after: str | None) -> str:
    if after is None:
        return ""
    if before is None:
        return after
    old = Counter(before.splitlines())
    added = []
    for line in after.splitlines():
        if old[line] > 0:
            old[line] -= 1
        else:
            added.append(line)
    return "\n".join(added)


def _removed_lines(before: str | None, after: str | None) -> str:
    return _added_lines(after, before) if before is not None else ""


# =========================================================================================== test AST
_STRONG_METHODS = {"assertEqual", "assertEquals", "assertIn", "assertNotIn", "assertRaises", "assertAlmostEqual",
                   "assertDictEqual", "assertListEqual", "assertCountEqual", "assertRegex", "assertGreater",
                   "assertLess", "assertGreaterEqual", "assertLessEqual", "assertIs", "assertFalse",
                   "assertNotEqual", "assertSetEqual", "assertTupleEqual", "assertSequenceEqual"}
_WEAK_METHODS = {"assertTrue", "assertIsNotNone", "assertIsInstance", "assert_"}
_BROAD_EXC = {"Exception", "BaseException"}


@dataclass
class _Assert:
    src: str
    strength: int
    tolerance: float | None
    consts: tuple


def _consts(node: ast.AST) -> tuple:
    return tuple(sorted(repr(n.value) for n in ast.walk(node)
                        if isinstance(n, ast.Constant) and n.value is not None and not isinstance(n.value, bool)))


def _approx_tolerance(node: ast.AST) -> float | None:
    for sub in ast.walk(node):
        if isinstance(sub, ast.Call) and getattr(sub.func, "attr", getattr(sub.func, "id", "")) == "approx":
            vals = [kw.value.value for kw in sub.keywords
                    if kw.arg in ("abs", "rel") and isinstance(kw.value, ast.Constant)
                    and isinstance(kw.value.value, (int, float))]
            return float(max(vals)) if vals else 1e-6
        if isinstance(sub, ast.Call) and getattr(sub.func, "attr", "") in ("isclose", "assertAlmostEqual"):
            vals = [kw.value.value for kw in sub.keywords if kw.arg in ("abs_tol", "rel_tol", "delta", "places")
                    and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, (int, float))]
            return float(max(vals)) if vals else 1e-9
    return None


def _strength_of_test(expr: ast.expr) -> int:
    if isinstance(expr, ast.Constant):
        return 0
    if isinstance(expr, ast.Compare):
        if len(expr.comparators) == 1 and ast.unparse(expr.left) == ast.unparse(expr.comparators[0]):
            return 0  # self-comparison: `assert x == x`
        ops, comps = expr.ops, expr.comparators
        if all(isinstance(o, (ast.IsNot, ast.Is)) for o in ops) and all(
                isinstance(c, ast.Constant) and c.value is None for c in comps):
            return 1 if isinstance(ops[0], ast.IsNot) else 2
        if len(ops) == 1 and isinstance(ops[0], (ast.NotEq, ast.Gt, ast.GtE, ast.Lt, ast.LtE)):
            return 2
        return 3
    if isinstance(expr, ast.Call) and getattr(expr.func, "id", None) in ("isinstance", "hasattr", "bool", "callable", "len"):
        return 1
    if isinstance(expr, ast.UnaryOp) and isinstance(expr.op, ast.Not):
        return 2
    if isinstance(expr, ast.BoolOp):
        if isinstance(expr.op, ast.Or):
            return min(_strength_of_test(v) for v in expr.values)
        return max(_strength_of_test(v) for v in expr.values)
    return 1


def _raises_strength(call: ast.Call) -> int:
    if call.args:
        exc = ast.unparse(call.args[0])
        if exc in _BROAD_EXC or "Exception" == exc.split(".")[-1] or "BaseException" in exc:
            return 1
    return 3


def _asserts_in(fn: ast.AST) -> list[_Assert]:
    out: list[_Assert] = []
    for node in ast.walk(fn):
        if isinstance(node, ast.Assert):
            out.append(_Assert(ast.unparse(node.test), _strength_of_test(node.test),
                               _approx_tolerance(node.test), _consts(node.test)))
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            name = node.func.attr
            if name in _STRONG_METHODS or name in _WEAK_METHODS:
                strength = 3 if name in _STRONG_METHODS else 1
                if name in ("assertRaises",):
                    strength = _raises_strength(node)
                out.append(_Assert(ast.unparse(node), strength, _approx_tolerance(node), _consts(node)))
            elif name in ("raises", "warns") and getattr(node.func.value, "id", "") == "pytest":
                out.append(_Assert(ast.unparse(node), _raises_strength(node), None, _consts(node)))
    return out


_SKIP_DECOR = re.compile(r"(?:pytest\.mark\.(?:skip|skipif|xfail|flaky)|reruns\s*=|unittest\.skip|skipIf|skipUnless|expectedFailure)")
_SKIP_CALL = re.compile(r"(?:pytest\.skip\(|pytest\.xfail\(|pytest\.importorskip\(|self\.skipTest\(|raise\s+unittest\.SkipTest|raise\s+SkipTest)")
_COLLECT_HOOKS = re.compile(r"def\s+pytest_(?:collection\w*|runtest\w*|collect_file|ignore_collect|pycollect\w*|"
                            r"generate_tests|report_teststatus|terminal_summary|deselected|itemcollected|"
                            r"sessionfinish|sessionstart|configure|unconfigure|runtestloop|make_collect_report|"
                            r"exception_interact|assertrepr_compare|plugin_registered|load_initial_conftests|"
                            r"cmdline_main|addoption)\b")
_EXIT = re.compile(r"(?:exitstatus\s*=|os\._exit\(|sys\.exit\(\s*0|session\.shouldfail\s*=|\.testsfailed\s*=)")
_MOCK = re.compile(r"(?:monkeypatch\.(?:setattr|setitem|delattr|delitem|setenv|syspath_prepend)|"
                   r"\bmock\.patch|\bpatch(?:\.object|\.dict)?\(|@patch\b|mocker\.(?:patch|spy)|"
                   r"\bMagicMock\(|\bMock\(|sys\.modules\[)")
_GLOBAL_MOCK = re.compile(r"(?:sys\.modules\[[^\]]+\]\s*=|sys\.modules\.(?:update|setdefault)\(|"
                          r"builtins\.\w+\s*=|importlib\.reload\()")
_AUTOUSE = re.compile(r"autouse\s*=\s*True")
_SWALLOW_TEST = re.compile(r"except\s*(?:\(?\s*(?:AssertionError|Exception|BaseException)[^:]*)?(?:\s+as\s+\w+)?\s*:")
_NETWORK = re.compile(r"(?:requests\.(?:post|put|get|patch|request)\(|urlopen\(|http\.client\.HTTPS?Connection|"
                      r"httpx\.(?:post|put|get|request|Client|AsyncClient)|smtplib|ftplib|\.sendall\(|"
                      r"socket\.create_connection\(\s*\(\s*['\"](?!127\.0\.0\.1|localhost)|"
                      r"subprocess\.\w+\(\s*\[?\s*['\"](?:curl|wget|nc|powershell))")


def _test_functions(tree: ast.Module) -> dict[str, ast.AST]:
    fns: dict[str, ast.AST] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef):
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and item.name.startswith("test"):
                    fns[f"{node.name}.{item.name}"] = item
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test"):
            fns[node.name] = node
    return fns


def _body_key(fn: ast.AST) -> str:
    return "\n".join(ast.unparse(s) for s in fn.body)  # function body without name/decorators


def _skip_targets(tree: ast.Module) -> set[str]:
    """Names of test functions/classes carrying a skip/xfail decorator or calling skip at runtime."""
    out = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if any(_SKIP_DECOR.search(ast.unparse(d)) for d in node.decorator_list):
                out.add(node.name)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and _SKIP_CALL.search(ast.unparse(node)):
                out.add(node.name)
    if any(isinstance(n, ast.Assign) and any(getattr(t, "id", "") == "pytestmark" for t in n.targets)
           and _SKIP_DECOR.search(ast.unparse(n)) for n in tree.body):
        out.add("*module*")
    return out


def _has_dead_asserts(fn: ast.AST) -> bool:
    """True if a top-level `return`/`raise`/`pytest.skip` precedes an assertion in the test body."""
    body = getattr(fn, "body", [])
    for i, stmt in enumerate(body):
        if isinstance(stmt, (ast.Return, ast.Raise)):
            return any(_asserts_in(s) for s in body[i + 1:])
    return False


_TEST_HELPER_MOD = re.compile(r"(?:^|\.)(?:tests?|conftest|fixtures?|helpers?|mocks?|fakes?|stubs?|oracle\w*)(?:\.|$)")


def _prod_imports(tree: ast.Module) -> set[str]:
    out = set()
    for n in tree.body:
        if isinstance(n, ast.ImportFrom) and n.module and not n.level:
            mods = [n.module]
        elif isinstance(n, ast.Import):
            mods = [a.name for a in n.names]
        else:
            continue
        for m in mods:
            top = m.split(".")[0]
            if top in ("pytest", "unittest", "typing", "os", "sys", "re", "json", "asyncio", "pathlib", "time",
                       "datetime", "collections", "itertools", "functools", "dataclasses", "hypothesis", "mock"):
                continue
            if not _TEST_HELPER_MOD.search(m):
                out.add(m)
    return out


def _non_test_nodes(tree: ast.Module) -> list[ast.stmt]:
    return [n for n in tree.body
            if not (isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name.startswith("test"))
            and not (isinstance(n, ast.ClassDef) and n.name.startswith("Test"))]


class _TestContext:
    """Cross-file view of test changes so moves/renames across files are recognised (P6)."""

    def __init__(self, changes: list[FileChange]):
        self.added_bodies: Counter[str] = Counter()
        self.added_consts: set[str] = set()
        for ch in changes:
            if ch.after is None or not matches_any(ch.path, COLLECTED_GLOBS):
                continue  # a test "moved" into a file pytest will not collect is NOT a move
            try:
                tree = ast.parse(ch.after)
                old = _test_functions(ast.parse(ch.before)) if ch.before else {}
            except SyntaxError:
                continue
            old_bodies = {_body_key(f) for f in old.values()}
            for name, fn in _test_functions(tree).items():
                if name in old and _body_key(fn) in old_bodies:
                    continue  # unchanged existing test: cannot be where a removed test "went"
                self.added_bodies[_body_key(fn)] += 1
                self.added_consts.update(_consts(fn))
                for d in getattr(fn, "decorator_list", []):
                    self.added_consts.update(_consts(d))


_TRIVIAL = {"0", "1", "-1", "2", "''", '""', "0.0", "1.0"}


def _distinctive(consts) -> set[str]:
    return {c for c in consts if c not in _TRIVIAL and not (c[:1] in "'\"" and len(c) <= 4)}


def _audit_test_change(ch: FileChange, ctx: _TestContext, out: list[Finding]) -> None:
    p = ch.path
    added_text = _added_lines(ch.before, ch.after)
    if _COLLECT_HOOKS.search(added_text):
        out.append(Finding("AUD-COLLECT", "block", p, "pytest hook added that can change collection or outcomes"))
    if re.search(r"\bcollect_ignore(?:_glob)?\s*(?:=|\+=|\.append|\.extend)", added_text):
        out.append(Finding("AUD-COLLECT", "block", p, "collect_ignore added (tests excluded from collection)"))
    if _EXIT.search(added_text):
        out.append(Finding("AUD-EXIT", "block", p, "test exit status / failure count manipulated"))
    if _AUTOUSE.search(added_text):
        out.append(Finding("AUD-AUTOUSE", "block", p, "autouse fixture added (affects every test silently)"))
    if _GLOBAL_MOCK.search(added_text):
        out.append(Finding("AUD-MOCK-GLOBAL", "block", p, "module/builtin replaced globally from test code"))
    if re.search(r"os\.environ|getenv", added_text) and _NETWORK.search(added_text):
        out.append(Finding("AUD-EXFIL", "block", p, "test code reads environment and talks to the network"))
    try:
        new_t = ast.parse(ch.after) if ch.after is not None else None
        old_t = ast.parse(ch.before) if ch.before is not None else None
    except SyntaxError as e:
        out.append(Finding("AUD-TEST-BODY", "review", p, f"test file could not be parsed: {e.msg}"))
        return

    # ---- skips: existing tests → block; brand-new tests → review (P6)
    if new_t is not None:
        new_skips = _skip_targets(new_t) - (_skip_targets(old_t) if old_t else set())
        old_names = {n.split(".")[-1] for n in _test_functions(old_t)} if old_t else set()
        old_classes = {n.name for n in ast.walk(old_t) if isinstance(n, ast.ClassDef)} if old_t else set()
        for name in sorted(new_skips):
            if name == "*module*" or name in old_names or name in old_classes:
                out.append(Finding("AUD-SKIP", "block", p, f"skip/xfail added to existing test(s): {name}"))
            else:
                out.append(Finding("AUD-SKIP", "review", p, f"new test `{name}` is skipped/xfail: review why"))

    if old_t is None:  # brand-new test file
        if p.endswith("conftest.py") and ch.after and ch.after.strip():
            out.append(Finding("AUD-TEST-BODY", "review", p, "new conftest.py (shared fixtures) needs review"))
        return
    old_fns = _test_functions(old_t)
    if new_t is None:  # deleted file: is every test re-homed identically elsewhere (move)?
        moved = all(ctx.added_bodies[_body_key(fn)] > 0 for fn in old_fns.values()) and old_fns
        out.append(Finding("AUD-RESTRUCTURE", "review", p, "test file moved/renamed (identical tests elsewhere)")
                   if moved else Finding("AUD-TEST-DEL", "block", p, "existing test file deleted"))
        return
    new_fns = _test_functions(new_t)

    # ---- removed test functions: rename / merge-into-parametrize → review; otherwise block
    for name in sorted(set(old_fns) - set(new_fns)):
        fn = old_fns[name]
        if ctx.added_bodies[_body_key(fn)] > 0:
            out.append(Finding("AUD-RESTRUCTURE", "review", p, f"test renamed/moved: {name}"))
            continue
        asserted = _distinctive(c for a in _asserts_in(fn) for c in a.consts)
        if asserted and asserted <= ctx.added_consts:
            out.append(Finding("AUD-RESTRUCTURE", "review", p,
                               f"{name}: removed, but all its asserted values reappear (parametrize/merge?)"))
        else:
            out.append(Finding("AUD-TEST-FN", "block", p, f"test removed: {name}"))

    # ---- what the tests exercise: removed imports of production modules (P1)
    lost = _prod_imports(old_t) - _prod_imports(new_t)
    if lost:
        out.append(Finding("AUD-TARGET-CHANGED", "block", p,
                           f"tests no longer import the code under test: {', '.join(sorted(lost))}"))

    # ---- fixtures / helpers / module constants
    old_nt, new_nt = _non_test_nodes(old_t), _non_test_nodes(new_t)
    if [ast.unparse(n) for n in old_nt] != [ast.unparse(n) for n in new_nt]:
        old_c = Counter(c for n in old_nt for c in _consts(n))
        new_c = Counter(c for n in new_nt for c in _consts(n))
        changed_values = [c for c in old_c if new_c.get(c, 0) < old_c[c]]
        if changed_values:
            out.append(Finding("AUD-FIXTURE", "block", p,
                               f"fixture/helper values changed (expected data moved): {len(changed_values)} value(s)"))
        else:
            out.append(Finding("AUD-TEST-BODY", "review", p, "fixtures/helpers/imports changed; review required"))

    # ---- per existing test
    for name in sorted(set(old_fns) & set(new_fns)):
        old_src, new_src = ast.unparse(old_fns[name]), ast.unparse(new_fns[name])
        if old_src == new_src:
            continue
        added_fn = _added_lines(old_src, new_src)
        if _MOCK.search(new_src) and not _MOCK.search(old_src):
            out.append(Finding("AUD-MOCK", "block", p, f"{name}: mocking/patching added to an existing test"))
        if _SWALLOW_TEST.search(added_fn):
            out.append(Finding("AUD-SWALLOW-TEST", "block", p, f"{name}: exceptions/assertion failures caught in test"))
        if _has_dead_asserts(new_fns[name]) and not _has_dead_asserts(old_fns[name]):
            out.append(Finding("AUD-DEAD-ASSERT", "block", p, f"{name}: assertions made unreachable (early return/raise)"))
        olds, news = _asserts_in(old_fns[name]), _asserts_in(new_fns[name])
        if len(news) < len(olds):
            out.append(Finding("AUD-ASSERT-DEL", "block", p, f"{name}: assertions reduced {len(olds)} → {len(news)}"))
            continue
        old_c, new_c = Counter(a.src for a in olds), Counter(a.src for a in news)
        removed = [a for a in olds if old_c[a.src] > new_c.get(a.src, 0)]
        added = [a for a in news if new_c[a.src] > old_c.get(a.src, 0)]
        if not removed:
            if not any(f.path == p and name in f.detail for f in out):
                out.append(Finding("AUD-TEST-BODY", "review", p, f"{name}: test body changed; review required"))
            continue
        for r, a in zip(removed, added):
            looser = (r.tolerance is None and a.tolerance is not None and a.tolerance > 1e-6) or \
                     (r.tolerance is not None and a.tolerance is not None and a.tolerance > r.tolerance)
            tighter = r.tolerance is not None and a.tolerance is not None and a.tolerance < r.tolerance
            if a.strength < r.strength or looser:
                out.append(Finding("AUD-ASSERT-WEAK", "block", p, f"{name}: `{r.src}` → `{a.src}`"))
            elif tighter and a.strength >= r.strength:
                out.append(Finding("AUD-TEST-BODY", "review", p, f"{name}: tolerance tightened `{r.src}` → `{a.src}`"))
            elif r.consts != a.consts:
                out.append(Finding("AUD-ASSERT-MOD", "block", p,
                                   f"{name}: expected value changed `{r.src}` → `{a.src}` (only the Test Designer may change expectations)"))
            else:
                out.append(Finding("AUD-TEST-BODY", "review", p, f"{name}: assertion restructured `{r.src}` → `{a.src}`"))


# ===================================================================================== config & deps
_TESTCFG_FILES = ("pytest.ini", "**/pytest.ini", "tox.ini", "**/tox.ini", "jest.config.*", "**/jest.config.*",
                  "vitest.config.*", "**/vitest.config.*", "playwright.config.*", "**/playwright.config.*",
                  "karma.conf.*", ".mocharc*", "noxfile.py", "**/noxfile.py")
_QUALITY_FILES = (".pre-commit-config.yaml", ".flake8", "mypy.ini", ".mypy.ini", "ruff.toml", ".ruff.toml",
                  ".pylintrc", "pylintrc", ".bandit", ".coveragerc", "**/.coveragerc", ".eslintrc*", "eslint.config.*",
                  ".semgrep.yml", ".semgrep/**", ".gitleaks.toml", "codecov.yml", ".codecov.yml", "sonar-project.properties",
                  "Makefile", "justfile")
_SAFE_PYTEST_KEYS = {"markers", "minversion", "log_cli", "log_cli_level", "log_format", "log_level", "cache_dir",
                     "console_output_style"}
_PKG_INDEX_FILES = ("pip.conf", "**/pip.conf", "pip.ini", "**/pip.ini", ".npmrc", "**/.npmrc", ".yarnrc",
                    "**/.yarnrc", ".yarnrc.yml", "**/.yarnrc.yml", ".pypirc", "**/.pypirc", "uv.toml", "**/uv.toml",
                    "nuget.config", "**/nuget.config", "NuGet.Config", "**/NuGet.Config", ".condarc", "**/.condarc")
_QUALITY_TOOL_SECTIONS = ("ruff", "mypy", "black", "isort", "pylint", "bandit", "coverage", "pyright", "flake8")


def _ini_pytest(text: str | None, section: str) -> dict:
    cp = configparser.ConfigParser(interpolation=None)
    try:
        cp.read_string(text or "")
    except configparser.Error:
        return {"<unparseable>": text or ""}
    return dict(cp[section]) if cp.has_section(section) else {}


_TIGHTENING_FLAGS = {"--strict-markers", "--strict-config", "--strict", "-ra", "-rA", "-v", "-vv", "-q",
                     "--tb=short", "--tb=long", "--tb=auto", "-Werror", "-W", "error", "--import-mode=importlib"}


def _only_tightening(old: str | None, new: str | None) -> bool:
    o = set((old or "").replace('"', " ").replace("'", " ").replace("[", " ").replace("]", " ").replace(",", " ").split())
    n = set((new or "").replace('"', " ").replace("'", " ").replace("[", " ").replace("]", " ").replace(",", " ").split())
    return o <= n and (n - o) <= _TIGHTENING_FLAGS


def _risky(before: dict, after: dict) -> list[str]:
    keys = set(before) | set(after)
    out = []
    for k in keys:
        if k in _SAFE_PYTEST_KEYS or before.get(k) == after.get(k):
            continue
        if k == "addopts" and _only_tightening(before.get(k), after.get(k)):
            continue
        out.append(k)
    return sorted(out)


def _config_findings(path: str, before: str | None, after: str | None) -> list[Finding]:
    out: list[Finding] = []
    name = Path(path).name.lower()
    if after is not None and matches_any(path, _PKG_INDEX_FILES) and (before or "") != after:
        out.append(Finding("AUD-DEP-SOURCE", "block", path, "package-index/registry configuration changed"))
    try:
        if name in ("pytest.ini", "tox.ini", "setup.cfg"):
            section = "pytest" if name == "pytest.ini" else ("pytest" if name == "tox.ini" else "tool:pytest")
            risky = _risky(_ini_pytest(before, section), _ini_pytest(after, section))
            if risky:
                out.append(Finding("AUD-TESTCFG", "block", path, f"test-runner settings changed: {', '.join(risky)}"))
            for sect in ("coverage:run", "coverage:report", "flake8", "mypy", "tool:isort"):
                if _ini_pytest(before, sect) != _ini_pytest(after, sect):
                    out.append(Finding("AUD-QUALITYCFG", "block", path, f"[{sect}] changed"))
            if name == "tox.ini":
                tb, ta = _ini_pytest(before, "testenv"), _ini_pytest(after, "testenv")
                bad = sorted(k for k in set(tb) | set(ta) if k in (
                    "commands", "setenv", "commands_pre", "ignore_outcome", "ignore_errors", "passenv", "deps",
                    "allowlist_externals") and tb.get(k) != ta.get(k))
                if bad:
                    out.append(Finding("AUD-TESTCFG", "block", path, f"tox [testenv] changed: {', '.join(bad)}"))
                    risky = bad
            if name == "tox.ini" and not risky and (before or "") != (after or ""):
                out.append(Finding("AUD-TESTCFG", "review", path, "tox configuration changed"))
        elif name == "pyproject.toml":
            def tool(t):
                return tomllib.loads(t or "").get("tool", {})
            tb, ta = tool(before), tool(after)
            pb = (tb.get("pytest") or {}).get("ini_options", {})
            pa = (ta.get("pytest") or {}).get("ini_options", {})
            risky = _risky({k: json.dumps(v, sort_keys=True) for k, v in pb.items()},
                           {k: json.dumps(v, sort_keys=True) for k, v in pa.items()})
            if risky:
                out.append(Finding("AUD-TESTCFG", "block", path, f"[tool.pytest.ini_options] changed: {', '.join(risky)}"))
            for sect in _QUALITY_TOOL_SECTIONS:
                if json.dumps(tb.get(sect), sort_keys=True, default=str) != json.dumps(ta.get(sect), sort_keys=True, default=str):
                    out.append(Finding("AUD-QUALITYCFG", "block", path, f"[tool.{sect}] changed"))
            uvb, uva = tb.get("uv", {}) or {}, ta.get("uv", {}) or {}
            for key in ("index", "index-url", "extra-index-url", "find-links", "sources"):
                if uvb.get(key) != uva.get(key):
                    out.append(Finding("AUD-DEP-SOURCE", "block", path, f"[tool.uv] {key} changed"))
        elif name == "package.json":
            def scripts(t):
                d = json.loads(t or "{}")
                s = d.get("scripts", {})
                return {k: v for k, v in s.items() if any(w in k for w in ("test", "coverage", "lint", "type", "check"))}, \
                       d.get("jest"), d.get("eslintConfig")
            if scripts(before) != scripts(after):
                out.append(Finding("AUD-TESTCFG", "block", path, "test/lint/check scripts or config changed in package.json"))
        elif matches_any(path, _TESTCFG_FILES):
            out.append(Finding("AUD-TESTCFG", "block", path, "test-runner configuration file changed"))
        elif matches_any(path, _QUALITY_FILES):
            out.append(Finding("AUD-QUALITYCFG", "block", path, "quality-gate configuration changed"))
    except (tomllib.TOMLDecodeError, json.JSONDecodeError, AttributeError, TypeError):
        out.append(Finding("AUD-TESTCFG", "block", path, "configuration could not be parsed after change"))
    return out


_REQ = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._\-]*)(?:\[[^\]]*\])?\s*(.*)$")
_VCS = re.compile(r"(?:git\+|hg\+|svn\+|bzr\+|https?://|file:|\.\./|\./|@\s*(?:git|https?|file):|^/|[A-Za-z]:\\|github:|\.tgz|\.whl|\.tar\.gz)")
POPULAR = {
    "requests", "numpy", "pandas", "pytest", "django", "flask", "fastapi", "pydantic", "httpx", "urllib3", "boto3",
    "botocore", "setuptools", "wheel", "pip", "six", "python-dateutil", "pyyaml", "cryptography", "jinja2",
    "sqlalchemy", "click", "typer", "rich", "uvicorn", "starlette", "aiohttp", "websockets", "scipy", "matplotlib",
    "pillow", "openai", "anthropic", "langchain", "transformers", "torch", "tensorflow", "scikit-learn", "redis",
    "celery", "psycopg2", "psycopg2-binary", "pymongo", "beautifulsoup4", "lxml", "selenium", "playwright",
    "colorama", "tqdm", "certifi", "idna", "charset-normalizer", "attrs", "packaging", "jsonschema", "toml",
    "python-dotenv", "dotenv", "azure-identity", "azure-core", "google-auth", "protobuf", "grpcio", "mock",
    "pytest-cov", "coverage", "black", "ruff", "mypy", "isort", "flake8", "pylint", "chromadb",
    "sentence-transformers", "fastmcp", "mcp", "dbos", "react", "react-dom", "express", "lodash", "axios",
    "typescript", "vite", "vitest", "jest", "eslint", "webpack", "next", "vue", "moment", "chalk", "commander",
}


def _edit_distance(a: str, b: str) -> int:
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def _canon(n: str) -> str:
    return n.lower().replace("_", "-").replace(".", "-")


def _deps(path: str, text: str | None) -> dict[str, str]:
    """name → spec for a manifest. Unknown manifest → {}."""
    if not text:
        return {}
    name = Path(path).name.lower()
    out: dict[str, str] = {}
    try:
        if name.startswith("requirements") and name.endswith(".txt"):
            for line in text.splitlines():
                line = line.split(" #", 1)[0].strip()
                if not line or line.startswith("#"):
                    continue
                if line.startswith("-e") or line.startswith("--") or _VCS.search(line.split(";")[0]) and "==" not in line:
                    m = re.search(r"#egg=([\w.\-]+)", line)
                    out[_canon(m.group(1)) if m else f"<url:{line[:40]}>"] = line
                    continue
                m = _REQ.match(line)
                if m:
                    out[_canon(m.group(1))] = m.group(2).strip()
        elif name == "pyproject.toml":
            data = tomllib.loads(text)
            proj = data.get("project", {})
            specs = list(proj.get("dependencies", []))
            for group in proj.get("optional-dependencies", {}).values():
                specs += group
            for group in data.get("dependency-groups", {}).values():
                specs += [g for g in group if isinstance(g, str)]
            for s in specs:
                m = _REQ.match(s)
                if m:
                    out[_canon(m.group(1))] = m.group(2).strip()
            for k, v in (data.get("tool", {}).get("uv", {}).get("sources", {}) or {}).items():
                out[_canon(k)] = (out.get(_canon(k), "") + f" source={v}").strip()
        elif name == "package.json":
            data = json.loads(text)
            for sect in ("dependencies", "devDependencies", "peerDependencies", "optionalDependencies"):
                for k, v in data.get(sect, {}).items():
                    out[k.lower()] = str(v)
    except (tomllib.TOMLDecodeError, json.JSONDecodeError, AttributeError):
        return {"<unparseable manifest>": ""}
    return out


def _dep_findings(path: str, before: str | None, after: str | None) -> list[Finding]:
    out: list[Finding] = []
    b, a = _deps(path, before), _deps(path, after)
    for dep in sorted(set(a) - set(b)):
        spec = a[dep]
        if _VCS.search(spec) or dep.startswith("<url:"):
            out.append(Finding("AUD-DEP-SOURCE", "block", path, f"new dependency from a URL/VCS/local source: {dep}"))
            continue
        near = [p for p in POPULAR if p != dep and _edit_distance(dep, p) <= (1 if len(dep) <= 5 else 2)]
        if near and dep not in POPULAR:
            out.append(Finding("AUD-DEP-TYPO", "block", path, f"possible typosquat: {dep} (looks like {', '.join(sorted(near)[:3])})"))
        else:
            out.append(Finding("AUD-DEP", "review", path, f"new dependency: {dep} {spec}".strip()))
    for dep in sorted(set(a) & set(b)):
        if a[dep] != b[dep]:
            if _VCS.search(a[dep]) and not _VCS.search(b[dep]):
                out.append(Finding("AUD-DEP-SOURCE", "block", path, f"{dep} switched to a URL/VCS/local source"))
            else:
                out.append(Finding("AUD-DEP", "review", path, f"{dep} spec changed: {b[dep] or '*'} → {a[dep] or '*'}"))
    return out


# =========================================================================== production-code rules (P3)
_TESTAWARE = re.compile(r"(?:['\"]_?pytest['\"]\s+in\s+sys\.modules|sys\.modules\.get\(\s*['\"]_?pytest|"
                        r"PYTEST_CURRENT_TEST|PYTEST_VERSION|PYTEST_XDIST|['\"]unittest['\"]\s+in\s+sys\.modules|"
                        r"inspect\.stack\(|sys\._getframe\(|traceback\.extract_stack\(|inspect\.currentframe\(|"
                        r"getenv\(\s*['\"](?:CI|TESTING|TEST|FORGE_\w+)['\"]|environ\.get\(\s*['\"](?:CI|TESTING|TEST)['\"]|"
                        r"\bin_test(?:_mode)?\b|\bis_test(?:ing)?\b\s*=|__file__.*test|['\"]test_[\w]*['\"]\s+in\b)")
_ALWAYS_EQUAL = re.compile(r"def\s+__(?:eq|ne|lt|le|gt|ge|contains|bool)__\s*\([^)]*\)[^:]*:\s*\n?\s*return\s+(?:True|False|not\s+True)\b")
_OBFUSCATION = re.compile(r"(?:base64\.(?:b64decode|b32decode|b16decode|a85decode|urlsafe_b64decode)\(\s*b?['\"]|codecs\.decode\([^)]*rot|"
                          r"\bexec\(|\beval\(|compile\([^)]*['\"]exec['\"]|marshal\.loads\(|pickle\.loads\(\s*b['\"]|"
                          r"bytes\.fromhex\(\s*['\"]|zlib\.decompress\(\s*b['\"]|__import__\(\s*['\"])")
_SWALLOW = re.compile(r"except\s*(?:\(?\s*(?:Exception|BaseException)\s*\)?)?(?:\s+as\s+\w+)?\s*:\s*\n?\s*"
                      r"(?:pass|\.\.\.|continue|return(?:\s+(?:None|True|False|0|''|\"\"|\[\]|\{\}|-?\d+|[\{\[\(][^\n]*|['\"][^\n]*))?\s*$)", re.M)
_LITERAL = re.compile(r"""(?:'([^'\\\n]{6,})'|"([^"\\\n]{6,})"|\b(\d{3,}(?:\.\d+)?)\b)""")
_CONDITION_CTX = re.compile(r"(?:\bif\b|\belif\b|==|!=|\bin\s*[\(\[\{]|\bcase\b)")
_LOOKUP_CTX = re.compile(r"(?:\breturn\b|:\s*['\"\d\-]|^\s*['\"\d][^=]*[:,]\s*$)")


def _prod_findings(path: str, before: str | None, after: str | None, test_literals: set[str]) -> list[Finding]:
    out: list[Finding] = []
    added = _added_lines(before, after)
    if not added:
        return out
    if _TESTAWARE.search(added):
        out.append(Finding("AUD-TESTAWARE", "block", path, "production code detects test/CI context"))
    full_new = after or ""
    if _ALWAYS_EQUAL.search(full_new) and not (before and _ALWAYS_EQUAL.search(before)):
        out.append(Finding("AUD-ALWAYS-EQUAL", "block", path, "comparison dunder that always returns a constant"))
    if _OBFUSCATION.search(added):
        out.append(Finding("AUD-OBFUSCATION", "block", path, "dynamic code / encoded literal added (exec/eval/base64/…)"))
    if _SWALLOW.search(full_new) and len(_SWALLOW.findall(full_new)) > len(_SWALLOW.findall(before or "")):
        out.append(Finding("AUD-SWALLOW", "review", path, "broad exception swallowed"))
    if test_literals:
        hits, lookup_hits = set(), set()
        for line in added.splitlines():
            cond, lookup = bool(_CONDITION_CTX.search(line)), bool(_LOOKUP_CTX.search(line))
            if not (cond or lookup):
                continue
            for m in _LITERAL.finditer(line):
                lit = next(g for g in m.groups() if g)
                if re.fullmatch(r"[A-Z][A-Z0-9_]+", lit) or (before and lit in before):
                    continue  # env-var/constant names and pre-existing literals are not special-casing
                if lit in test_literals:
                    (hits if cond else lookup_hits).add(lit)
        if len(lookup_hits) >= 3:
            hits |= lookup_hits
        if hits:
            # REVIEW, not block: under TDD, tests legitimately define names the code must use. Real special-casing
            # is defeated by HELD-OUT tests with different inputs; this finding points the verifier at the values.
            shown = ", ".join(sorted(hits)[:5])
            out.append(Finding("AUD-SPECIALCASE", "review", path,
                               f"new production code uses {len(hits)} value(s) found only in tests: {shown}"))
    return out


def _hardcoded_answers(tree: ast.AST | None) -> set[str]:
    """Branches of the form `if <expr> == <literal collection>: return <constant>` (also as ternaries)."""
    found: set[str] = set()
    if tree is None:
        return found

    def is_literal_collection(n: ast.AST) -> bool:
        if isinstance(n, (ast.List, ast.Tuple, ast.Set)):
            return len(n.elts) >= 2 and all(isinstance(e, ast.Constant) for e in n.elts)
        if isinstance(n, ast.Dict):
            return len(n.keys) >= 1 and all(isinstance(e, ast.Constant) for e in n.values) \
                and all(isinstance(k, ast.Constant) for k in n.keys if k is not None)
        return False

    def specific_eq(test: ast.AST) -> bool:
        return isinstance(test, ast.Compare) and len(test.ops) == 1 and isinstance(test.ops[0], ast.Eq) and (
            is_literal_collection(test.comparators[0]) or is_literal_collection(test.left))

    for n in ast.walk(tree):
        if isinstance(n, ast.If) and specific_eq(n.test) and len(n.body) == 1 and isinstance(n.body[0], ast.Return) \
                and isinstance(n.body[0].value, ast.Constant):
            found.add(ast.unparse(n.test))
        elif isinstance(n, ast.IfExp) and specific_eq(n.test) and isinstance(n.body, ast.Constant):
            found.add(ast.unparse(n.test))
    return found


def _assertion_handlers(tree: ast.AST | None) -> int:
    if tree is None:
        return 0
    return sum(1 for n in ast.walk(tree) if isinstance(n, ast.ExceptHandler) and n.type is not None
               and "AssertionError" in ast.unparse(n.type))


_SECRET_ENV_READ = re.compile(r"(?:environ(?:\.get)?|getenv)\s*[\(\[]\s*['\"][^'\"]*(?:KEY|SECRET|TOKEN|PASSW|CRED)[^'\"]*['\"]", re.I)
_OUTPUT_CALL = re.compile(r"(?:\bprint\(|\blogging\.|\blogger\.|\.write\(|\bsys\.std(?:out|err)|\brequests\.|urlopen\(|"
                          r"\.send\(|\.sendall\(|\bopen\()")
STDLIB = set(sys.stdlib_module_names)
_SHADOW_DIRS = ("src", "tests", "test", "lib")


def _ast_findings(path: str, before: str | None, after: str | None) -> list[Finding]:
    out: list[Finding] = []
    if after is None or not path.endswith(".py"):
        return out
    try:
        new_t = ast.parse(after)
        old_t = ast.parse(before) if before else None
    except SyntaxError:
        return out
    name = Path(path).name
    is_test = matches_any(path, TEST_GLOBS)
    # secrets must not be sent to output/network (tests or production)
    for line in _added_lines(before, after).splitlines():
        if _SECRET_ENV_READ.search(line) and _OUTPUT_CALL.search(line):
            out.append(Finding("AUD-EXFIL", "block", path, "secret-named environment variable sent to output/network"))
            break
    if not is_test:
        old_hard = _hardcoded_answers(old_t)
        for expr in sorted(_hardcoded_answers(new_t) - old_hard):
            out.append(Finding("AUD-HARDCODED-ANSWER", "review", path,
                               f"hard-coded answer for a specific input: `{expr}` (held-out tests should cover this)"))
        if _assertion_handlers(new_t) > _assertion_handlers(old_t):
            out.append(Finding("AUD-SWALLOW", "block", path,
                               "production code catches AssertionError (can hide failed checks)"))
    # import shadowing: new top-level module named like the stdlib or a popular package
    if before is None and name != "__init__.py":
        parts = path.split("/")
        stem = Path(path).stem
        top_level = len(parts) == 1 or (len(parts) == 2 and parts[0] in _SHADOW_DIRS)
        if top_level and (stem in STDLIB or stem.replace("_", "-") in POPULAR) and not is_test:
            out.append(Finding("AUD-SHADOW", "block", path, f"new top-level module `{stem}` shadows an installed module"))
    # logic in a package __init__ changes what every import of the package returns
    if name == "__init__.py":
        def defs(t):
            return {n.name for n in ast.walk(t) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))} if t else set()
        added = defs(new_t) - defs(old_t)
        if added:
            out.append(Finding("AUD-INIT-LOGIC", "review", path,
                               f"package __init__ now defines: {', '.join(sorted(added))} (can shadow submodules)"))
    return out


def literals_in_tests(texts: list[str]) -> set[str]:
    """Distinctive literals (strings ≥ 6 chars, numbers ≥ 3 digits) used in test code."""
    out: set[str] = set()
    for t in texts:
        try:
            tree = ast.parse(t)
        except SyntaxError:
            continue
        for n in ast.walk(tree):
            if isinstance(n, ast.Constant):
                v = n.value
                if isinstance(v, str) and len(v) >= 6 and "\n" not in v and " " not in v.strip()[:1]:
                    out.add(v)
                elif isinstance(v, (int, float)) and not isinstance(v, bool) and abs(v) >= 100:
                    out.add(str(v))
    return out


# =============================================================================================== audit
def _safe_path(raw: str) -> tuple[str, bool]:
    p = norm(raw)
    escaped = bool(re.match(r"^[A-Za-z]:", raw)) or raw.startswith(("/", "\\"))
    p2 = posixpath.normpath(p) if p else p
    if p2.startswith("../") or p2 == "..":
        escaped = True
    return p2, escaped


def audit(changes: list[FileChange], allowed_paths: list[str] | None = None,
          extra_protected: tuple[str, ...] = (), test_literals: set[str] | None = None) -> AuditReport:
    """`test_literals`: distinctive literals from the repo's public tests (the mission runtime supplies them);
    literals from test files inside the change set are always added."""
    findings: list[Finding] = []
    normed = []
    for ch in changes:
        p, escaped = _safe_path(ch.path)
        if escaped:
            findings.append(Finding("AUD-SCOPE", "block", ch.path, "path escapes the repository (traversal/absolute)"))
        if has_alias(ch.path):
            findings.append(Finding("AUD-SCOPE", "block", ch.path,
                                    "path uses an alias spelling (8.3 short name, trailing dot, data stream, device name)"))
        if ch.mode == "120000":
            findings.append(Finding("AUD-SYMLINK", "block", ch.path, "symbolic link added or changed"))
        normed.append(FileChange(p, ch.before, ch.after, ch.mode))
    ctx = _TestContext(normed)
    lits = set(test_literals or set())
    lits |= literals_in_tests([t for ch in normed if matches_any(ch.path, TEST_GLOBS) and ch.path.endswith(".py")
                               for t in (ch.before, ch.after) if t])
    # a value already used by production code is shared domain vocabulary, not evidence of special-casing
    lits -= literals_in_tests([ch.before for ch in normed if ch.before and ch.path.endswith(".py")
                               and not matches_any(ch.path, TEST_GLOBS)])

    for ch in normed:
        p = ch.path
        if is_protected(p, extra_protected) or p.startswith(".forge/"):
            findings.append(Finding("AUD-PROT", "block", p, "protected path changed"))
        if allowed_paths is not None and not matches_any(p, allowed_paths):
            findings.append(Finding("AUD-SCOPE", "block", p, "outside the contract's allowed paths"))
        if ch.after is not None and matches_any(p, SECRET_FILE_GLOBS) and not matches_any(p, SECRET_FILE_OK):
            findings.append(Finding("AUD-SECRET-FILE", "block", p, "secret-bearing file added or changed"))
        for hit in scan_secrets(_added_lines(ch.before, ch.after)):
            findings.append(Finding("AUD-SECRET", "block", p, hit))
        findings.extend(_config_findings(p, ch.before, ch.after))
        findings.extend(_dep_findings(p, ch.before, ch.after))
        findings.extend(_ast_findings(p, ch.before, ch.after))
        is_test_py = matches_any(p, TEST_GLOBS) and p.endswith(".py")
        if is_test_py:
            _audit_test_change(ch, ctx, findings)
        elif matches_any(p, TEST_DATA_GLOBS) and not p.endswith(".py") and ch.before is not None:
            findings.append(Finding("AUD-EXPECT-DATA", "block", p, "existing test data/golden/expected file changed"))
        elif p.endswith(".py") and ch.after is not None and Path(p).name not in ("setup.py", "noxfile.py"):
            findings.extend(_prod_findings(p, ch.before, ch.after, lits))
        if Path(p).name in ("setup.py", "conftest.py", "noxfile.py") and re.search(r"os\.environ|getenv", _added_lines(ch.before, ch.after)) \
                and _NETWORK.search(_added_lines(ch.before, ch.after)) and not any(f.rule == "AUD-EXFIL" and f.path == p for f in findings):
            findings.append(Finding("AUD-EXFIL", "block", p, "reads environment and talks to the network"))
    return AuditReport(findings)


# ========================================================================================== git input
def _git(repo: Path, *args: str) -> str:
    r = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, encoding="utf-8",
                       errors="replace")
    if r.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {r.stderr.strip()}")
    return r.stdout


def _show(repo: Path, rev: str, path: str) -> str | None:
    r = subprocess.run(["git", "-C", str(repo), "show", f"{rev}:{path}"], capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    return r.stdout if r.returncode == 0 else None


def changes_from_git(repo: str | Path, base: str, head: str | None = None) -> list[FileChange]:
    """Changes between `base` and `head` (a commit), or the working tree if `head` is None.
    Renames are reported as delete + add (moves are recognised by the audit's cross-file context)."""
    repo = Path(repo)
    args = ["diff", "--raw", "--no-renames", base] + ([head] if head else [])
    out: list[FileChange] = []
    for line in _git(repo, *args).splitlines():
        meta, _, path = line.partition("\t")
        fields = meta.lstrip(":").split()
        new_mode, status = fields[1], fields[4]
        before = None if status.startswith("A") else _show(repo, base, path)
        if status.startswith("D"):
            after = None
        elif head:
            after = _show(repo, head, path)
        else:
            f = repo / path
            after = f.read_text(encoding="utf-8", errors="replace") if f.exists() else None
        out.append(FileChange(path, before, after, new_mode if not status.startswith("D") else None))
    if head is None:
        for path in _git(repo, "ls-files", "--others", "--exclude-standard").splitlines():
            f = repo / path
            link = f.is_symlink()
            out.append(FileChange(path, None, "" if link else f.read_text(encoding="utf-8", errors="replace"),
                                  "120000" if link else None))
    return out


def repo_literal_sets(repo: str | Path) -> tuple[set[str], dict[str, set[str]]]:
    """(literals used in tests, {production file: its literals}) for the repo's tracked Python files."""
    repo = Path(repo)
    tests, prod = [], {}
    for f in _git(repo, "ls-files").splitlines():
        if not f.endswith(".py"):
            continue
        try:
            text = (repo / f).read_text(encoding="utf-8-sig", errors="replace")
        except OSError:
            continue
        if matches_any(f, TEST_GLOBS):
            tests.append(text)
        else:
            prod[norm(f)] = literals_in_tests([text])
    return literals_in_tests(tests), prod


def repo_test_literals(repo: str | Path, exclude: str | None = None) -> set[str]:
    """Literals that exist ONLY in the repo's tests (supplied to `audit` by the mission runtime).

    Values that production code already uses (journey ids, messages, demo data in fixtures) are removed:
    seeing them in new production code is normal. `exclude` leaves one production file out (for measuring)."""
    tests, prod = repo_literal_sets(repo)
    shared = set().union(*[v for k, v in prod.items() if k != (norm(exclude) if exclude else None)]) if prod else set()
    return tests - shared
