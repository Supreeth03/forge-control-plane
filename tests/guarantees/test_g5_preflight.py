"""GUARANTEE G5: FORGE refuses to onboard a repo that leaks secrets or lacks git, and never prints secrets.

Fixtures reproduce the real patterns found in the first managed app (no git; `.env` inside `backend.zip`)
without touching that app.
"""
import zipfile

import pytest
from typer.testing import CliRunner

from forge.faces.cli import app
from forge.onboarding.preflight import run_preflight

pytestmark = pytest.mark.guarantee
KEY = "9f8e7d6c5b4a39281706f5e4d3c2b1a0"
APP = {"services/app.py": "import os\nKEY = os.getenv('SERVICE_API_KEY')\n",
       ".gitignore": ".env\n*.zip\n", ".env.example": "SERVICE_API_KEY=\n"}


def test_no_git_blocks(tmp_path):
    (tmp_path / "app.py").write_text("x = 1\n")
    rep = run_preflight(tmp_path)
    assert rep.blocked and "PF-NO-GIT" in rep.ids()


def test_clean_repo_ok(repo_factory):
    repo = repo_factory(APP)
    (repo / ".env").write_text(f"SERVICE_API_KEY={KEY}\n")  # local, ignored: allowed
    rep = run_preflight(repo)
    assert not rep.blocked, rep.findings
    assert "PF-SECRET-LOCAL" in rep.ids()


def test_env_inside_zip_blocks(repo_factory):
    repo = repo_factory(APP)
    with zipfile.ZipFile(repo / "backend.zip", "w") as z:
        z.writestr(".env", f"SERVICE_API_KEY={KEY}\n")
        z.writestr("app.py", "x=1\n")
    rep = run_preflight(repo)
    assert rep.blocked and "PF-SECRET-IN-ARCHIVE" in rep.ids()


def test_tracked_env_blocks(repo_factory):
    repo = repo_factory({**APP, ".gitignore": "", ".env": f"KEY={KEY}\n"})
    rep = run_preflight(repo)
    assert rep.blocked and "PF-SECRET-TRACKED" in rep.ids()


def test_unignored_env_is_high(repo_factory):
    repo = repo_factory({**APP, ".gitignore": ""})
    (repo / ".env").write_text(f"KEY={KEY}\n")
    rep = run_preflight(repo)
    assert "PF-SECRET-UNIGNORED" in rep.ids()


def test_secret_in_source_blocks(repo_factory):
    repo = repo_factory({**APP, "services/config.py": f'SERVICE_API_KEY = "{KEY}"\n'})
    rep = run_preflight(repo)
    assert rep.blocked and "PF-SECRET-IN-SOURCE" in rep.ids()


def test_init_refuses_and_never_prints_secret(repo_factory, tmp_path):
    repo = repo_factory(APP)
    with zipfile.ZipFile(repo / "backend.zip", "w") as z:
        z.writestr(".env", f"SERVICE_API_KEY={KEY}\n")
    (repo / "services" / "config.py").write_text(f'API_KEY = "{KEY}"\n')
    res = CliRunner().invoke(app, ["init", str(repo), "--home", str(tmp_path / "home")])
    assert res.exit_code == 2
    assert KEY not in res.output
    assert not (repo / ".forge").exists()


def test_init_creates_scaffold_when_clean(repo_factory, tmp_path):
    repo = repo_factory(APP)
    res = CliRunner().invoke(app, ["init", str(repo), "--home", str(tmp_path / "home")])
    assert res.exit_code == 0, res.output
    assert (repo / ".forge" / "gates.yaml").exists() and (repo / ".forge" / "project.yaml").exists()
    res = CliRunner().invoke(app, ["ledger", "verify", "--home", str(tmp_path / "home")])
    assert res.exit_code == 0 and "2 entries" in res.output
