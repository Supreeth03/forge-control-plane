"""Blueprint extraction + drift on a small generic app (FastAPI + FastMCP + LLM tools + env + tests)."""
import io

import pytest

from forge.blueprint.extract import extract
from forge.blueprint.store import diff, drift, load, save
from forge.home import project_home, project_id_for
from forge.onboarding.baseline import parse_pytest
from forge.policy.approval import ApprovalRefused, request_tty_approval
from tests.conftest import git

APP = {
    "svc/api.py": '﻿"""BOM on purpose."""\nfrom fastapi import FastAPI\nimport os\napp = FastAPI()\n'
                  'def _env(name, default=""):\n    return os.getenv(name, default)\n'
                  'KEY = _env("SVC_ENDPOINT")\nT = os.environ.get("SVC_TIMEOUT")\n'
                  '@app.get("/health")\ndef health():\n    return {}\n'
                  '@app.websocket("/ws")\nasync def ws(sock):\n    pass\n',
    "svc/mcp.py": 'from fastmcp import FastMCP\nbilling = FastMCP("billing", instructions="Billing tools.")\n'
                  '@billing.tool\ndef get_invoice(invoice_id: str) -> dict:\n    return {}\n'
                  '@billing.tool()\ndef refund(invoice_id: str, amount: int) -> dict:\n    return {}\n',
    "svc/tools.py": 'TOOLS = [{"type": "function", "name": "lookup_order", "parameters": {"type": "object", '
                    '"properties": {"order_id": {"type": "string"}}}}]\n',
    "scripts/run.sh": "python -m uvicorn svc.api:app --port 9000\n",
    "prompts/agent.md": "You are helpful.\n",
    "requirements.txt": "fastapi>=0.115\nhttpx==0.27.0\n",
    "tests/test_api.py": "import pytest\n@pytest.mark.parametrize('x', [1, 2])\ndef test_a(x):\n    assert x\n"
                         "def test_b():\n    assert 1\n",
    "README.md": "We have 12 tests.\n",
    ".env.example": "SVC_ENDPOINT=\n",
    ".env": "SVC_ENDPOINT=secret-value-should-never-be-read\n",
    ".gitignore": ".env\n",
    "logs/notes.md": "We have 77 tests. CANARY-LOG-7781\n",            # tracked but deny-listed
    "recordings/call.md": "Caller said 4111 tests CANARY-PII-2231\n",   # tracked but deny-listed
}


@pytest.fixture
def app_repo(repo_factory):
    return repo_factory(APP)


def test_extracts_contract_facts(app_repo):
    bp = extract(app_repo)
    s = bp.summary()
    assert {e.name for e in bp.by_kind("route")} == {"GET /health", "WS /ws"}       # BOM file parsed
    assert [e.name for e in bp.by_kind("mcp_server")] == ["billing"]
    assert {e.name: e.attrs["params"] for e in bp.by_kind("mcp_tool")} == {
        "get_invoice": ["invoice_id"], "refund": ["invoice_id", "amount"]}
    assert bp.elements["llm_tool:lookup_order"].attrs["params"] == ["order_id"]
    assert {e.name for e in bp.by_kind("env")} == {"SVC_ENDPOINT", "SVC_TIMEOUT"}   # incl. wrapper _env()
    assert bp.elements["service:svc.api:app"].attrs["ports"] == [9000]
    assert bp.elements["tests:tests/test_api.py"].attrs == {"functions": 2, "parametrized": 1}
    assert bp.by_kind("doc_claim")[0].attrs["claims_tests"] == 12
    assert bp.elements["dep:pypi:httpx"].attrs["pinned"] and not bp.elements["dep:pypi:fastapi"].attrs["pinned"]
    assert "extraction_gap" not in s


def test_never_reads_secret_files(app_repo):
    bp = extract(app_repo)
    blob = str(bp.to_dict())
    assert "secret-value-should-never-be-read" not in blob
    assert "CANARY" not in blob and "77" not in str([e.attrs for e in bp.by_kind("doc_claim")])
    assert not any(a.startswith(("logs/", "recordings/")) for e in bp.elements.values() for a in e.anchors)
    assert not any(".env:" in a and ".env.example" not in a for e in bp.elements.values() for a in e.anchors)


def test_unparseable_file_is_an_explicit_gap(repo_factory):
    repo = repo_factory({"bad.py": "def broken(:\n"})
    bp = extract(repo)
    assert [e.name for e in bp.by_kind("extraction_gap")] == ["bad.py"]


def test_drift_detects_renamed_tool_and_ignores_line_moves(app_repo):
    save(extract(app_repo), app_repo)
    assert drift(app_repo).clean
    # pure line move: not drift
    p = app_repo / "svc" / "mcp.py"
    p.write_text("\n\n" + p.read_text(encoding="utf-8"), encoding="utf-8")
    git(app_repo, "commit", "-qam", "move")
    assert drift(app_repo).clean
    # rename a tool + add a param: drift
    p.write_text(p.read_text(encoding="utf-8").replace("def refund(invoice_id: str, amount: int)",
                                                       "def issue_refund(invoice_id: str, amount: int, reason: str)"),
                 encoding="utf-8")
    git(app_repo, "commit", "-qam", "rename")
    d = drift(app_repo)
    assert {e.name for e in d.added} == {"issue_refund"} and {e.name for e in d.removed} == {"refund"}


def test_drift_detects_changed_port(app_repo):
    save(extract(app_repo), app_repo)
    (app_repo / "scripts" / "run.sh").write_text("python -m uvicorn svc.api:app --port 9100\n")
    git(app_repo, "commit", "-qam", "port")
    d = drift(app_repo)
    assert len(d.changed) == 1 and d.changed[0][1].attrs["ports"] == [9100]


def test_blueprint_roundtrip(app_repo):
    bp = extract(app_repo)
    save(bp, app_repo)
    again = load(app_repo)
    assert diff(bp, again).clean


@pytest.mark.parametrize("out,expected", [
    ("....\n98 passed, 2 skipped in 3.2s", {"passed": 98, "failed": 0, "errors": 0, "skipped": 2}),
    ("F.\n1 failed, 1 passed in 0.1s", {"passed": 1, "failed": 1, "errors": 0, "skipped": 0}),
    ("E\n1 error in 0.1s", {"passed": 0, "failed": 0, "errors": 1, "skipped": 0}),
    ("= 3 failed, 10 passed, 1 warning in 2s =", {"passed": 10, "failed": 3, "errors": 0, "skipped": 0}),
])
def test_parse_pytest(out, expected):
    assert parse_pytest(out) == expected


def test_project_homes_are_isolated(tmp_path):
    a = project_home(tmp_path / "app-a", tmp_path / "home").ensure(tmp_path / "app-a")
    b = project_home(tmp_path / "app-b", tmp_path / "home").ensure(tmp_path / "app-b")
    assert a.root != b.root and a.vault != b.vault and a.ledger_path != b.ledger_path
    assert project_id_for(tmp_path / "app-a") == project_id_for(str(tmp_path / "app-a"))
    assert a.repo_path() == (tmp_path / "app-a").resolve()


class _FakeTTY(io.StringIO):
    def isatty(self):
        return True


def test_approval_refused_without_tty():
    out = io.StringIO()
    with pytest.raises(ApprovalRefused, match="interactive terminal"):
        request_tty_approval("x", stdin=io.StringIO("y\n"), stdout=out)
    assert "Type this code" not in out.getvalue()   # no challenge is even shown to a headless caller


def test_approval_requires_matching_code():
    out = _FakeTTY()
    with pytest.raises(ApprovalRefused):
        request_tty_approval("x", stdin=_FakeTTY("WRONG1\n"), stdout=out)


def test_approval_with_correct_code():
    out = _FakeTTY()

    def read(_prompt):
        return out.getvalue().split("Type this code to confirm: ")[1][:6]
    ok = request_tty_approval("x", stdin=_FakeTTY(), stdout=out, read=read)
    assert ok.approver.startswith("human:") and ok.decision == "approve"
