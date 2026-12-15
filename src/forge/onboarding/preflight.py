"""Preflight: safety checks that run BEFORE any agent reads a repository.

FORGE refuses to onboard a project when:
  * it is not a git repository (no diffs, no provenance, no rollback, no independent review);
  * a secret-bearing file is tracked by git;
  * an archive contains a secret-bearing file (e.g. `.env` inside `backend.zip`);
  * credential-like strings appear in ordinary source files.

Findings never contain secret values, only file names and redacted hints.
"""
from __future__ import annotations

import os
import subprocess
import tarfile
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from forge.missions.audit import SECRET_FILE_GLOBS, SECRET_FILE_OK, scan_secrets
from forge.policy.paths import matches_any, norm

Severity = Literal["critical", "high", "info"]

SKIP_DIRS = {".git", ".venv", "venv", "node_modules", "__pycache__", ".pytest_cache", "dist", "build", ".forge-home"}
ARCHIVE_SUFFIXES = (".zip", ".tar", ".tar.gz", ".tgz", ".whl", ".jar")
TEXT_SUFFIXES = {".py", ".ts", ".tsx", ".js", ".jsx", ".json", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".md",
                 ".txt", ".sh", ".ps1", ".service", ".conf", ".env", ".xml", ".html", ".css", ".java", ".cs",
                 ".go", ".rb", ".php", ".sql", ".tf", ".bicep"}
MAX_SCAN_BYTES = 1_000_000


@dataclass(frozen=True)
class PreflightFinding:
    id: str
    severity: Severity
    path: str
    detail: str
    remedy: str


@dataclass
class PreflightReport:
    repo: str
    findings: list[PreflightFinding] = field(default_factory=list)

    @property
    def blocked(self) -> bool:
        return any(f.severity == "critical" for f in self.findings)

    def ids(self) -> set[str]:
        return {f.id for f in self.findings}


def _is_secret_file(path: str) -> bool:
    return matches_any(path, SECRET_FILE_GLOBS) and not matches_any(path, SECRET_FILE_OK)


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True,
                          encoding="utf-8", errors="replace")


def _walk(repo: Path):
    for root, dirs, files in os.walk(repo):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for f in files:
            full = Path(root) / f
            yield full, norm(str(full.relative_to(repo)))


def _archive_members(path: Path) -> list[str]:
    name = path.name.lower()
    try:
        if name.endswith((".zip", ".whl", ".jar")):
            with zipfile.ZipFile(path) as z:
                return z.namelist()
        if name.endswith((".tar", ".tar.gz", ".tgz")):
            with tarfile.open(path) as t:
                return t.getnames()
    except (zipfile.BadZipFile, tarfile.TarError, OSError):
        return ["<unreadable archive>"]
    return []


def run_preflight(repo: str | Path) -> PreflightReport:
    repo = Path(repo).resolve()
    rep = PreflightReport(str(repo))
    add = rep.findings.append
    if not repo.is_dir():
        add(PreflightFinding("PF-NOT-FOUND", "critical", str(repo), "directory does not exist", "check the path"))
        return rep

    is_git = _git(repo, "rev-parse", "--is-inside-work-tree").stdout.strip() == "true"
    tracked: set[str] = set()
    if not is_git:
        add(PreflightFinding(
            "PF-NO-GIT", "critical", ".", "not a git repository",
            "git init; add a .gitignore excluding .env, archives, recordings/ and logs/; make a baseline commit"))
    else:
        tracked = {norm(p) for p in _git(repo, "ls-files").stdout.splitlines()}

    for full, rel in _walk(repo):
        low = rel.lower()
        # 1. secret-bearing files on disk
        if _is_secret_file(rel):
            if rel in tracked:
                add(PreflightFinding("PF-SECRET-TRACKED", "critical", rel, "secret-bearing file is tracked by git",
                                     "git rm --cached it, add to .gitignore, rotate the credentials it held"))
            elif is_git and _git(repo, "check-ignore", "-q", rel).returncode != 0:
                add(PreflightFinding("PF-SECRET-UNIGNORED", "high", rel,
                                     "secret-bearing file exists and is not git-ignored",
                                     "add it to .gitignore before the next commit"))
            else:
                add(PreflightFinding("PF-SECRET-LOCAL", "info", rel,
                                     "local secret file present (agents are denied read access)",
                                     "keep it out of git; FORGE runners lease values via the secrets broker"))
            continue
        # 2. archives that contain secrets
        if low.endswith(ARCHIVE_SUFFIXES):
            members = _archive_members(full)
            bad = [m for m in members if _is_secret_file(norm(m))]
            if bad:
                add(PreflightFinding(
                    "PF-SECRET-IN-ARCHIVE", "critical", rel,
                    f"archive contains {len(bad)} secret-bearing file(s): " + ", ".join(sorted(bad)[:5]),
                    "delete or rebuild the archive without them; ROTATE the credentials if it was ever shared"))
            else:
                add(PreflightFinding("PF-ARCHIVE", "info", rel, "archive present (agents are denied read access)",
                                     "prefer not to keep build archives in the repo"))
            continue
        # 3. credential-like strings in ordinary files
        if full.suffix.lower() in TEXT_SUFFIXES:
            try:
                if full.stat().st_size > MAX_SCAN_BYTES:
                    continue
                hits = scan_secrets(full.read_text(encoding="utf-8", errors="ignore"))
            except OSError:
                continue
            if hits:
                add(PreflightFinding("PF-SECRET-IN-SOURCE", "critical", rel,
                                     f"{len(hits)} credential-like string(s): " + "; ".join(hits[:3]),
                                     "move to environment/secret store and rotate"))
    return rep
