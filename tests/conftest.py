from __future__ import annotations

import subprocess
from pathlib import Path

import pytest


def git(repo: Path, *args: str) -> str:
    r = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True)
    return r.stdout.strip()


def make_repo(root: Path, files: dict[str, str], commit: bool = True) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    git(root, "init", "-q")
    git(root, "config", "user.email", "forge-test@example.invalid")
    git(root, "config", "user.name", "forge-test")
    git(root, "config", "commit.gpgsign", "false")
    for rel, content in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    if commit:
        git(root, "add", "-A")
        git(root, "commit", "-q", "-m", "baseline")
    return root


@pytest.fixture
def repo_factory(tmp_path):
    def _make(files: dict[str, str], name: str = "repo", commit: bool = True) -> Path:
        return make_repo(tmp_path / name, files, commit)
    return _make
