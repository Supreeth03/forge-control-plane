"""FORGE home: where FORGE keeps state OUTSIDE every managed repository.

Layout (one isolated folder per project, so nothing leaks between projects or into repos):

    <FORGE_HOME>/
      engine.sqlite                 durable workflow state (all projects; workflow ids are project-qualified)
      projects/<project_id>/
        project.json                registration: repo path, created, FORGE version
        ledger.sqlite               this project's evidence ledger
        vault/                      RESTRICTED: held-out tests, red-team seeds, canaries, judge labels
        runs/                       eval/test run artifacts
        worktrees/                  isolated per-mission checkouts
        index/                      code index, context-pack manifests

Production: the same paths map to Postgres schemas + object-store prefixes per tenant/project, with ACLs
(builders get no credentials for vault/).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from forge import __version__


def forge_home() -> Path:
    return Path(os.environ.get("FORGE_HOME") or (Path.home() / ".forge-home"))


def project_id_for(repo: str | Path) -> str:
    repo = Path(repo).resolve()
    slug = re.sub(r"[^a-z0-9]+", "-", repo.name.lower()).strip("-") or "project"
    digest = hashlib.sha256(str(repo).lower().encode()).hexdigest()[:8]
    return f"{slug}-{digest}"


@dataclass(frozen=True)
class ProjectHome:
    root: Path
    project_id: str

    @property
    def ledger_path(self) -> Path: return self.root / "ledger.sqlite"
    @property
    def vault(self) -> Path: return self.root / "vault"
    @property
    def runs(self) -> Path: return self.root / "runs"
    @property
    def worktrees(self) -> Path: return self.root / "worktrees"
    @property
    def index(self) -> Path: return self.root / "index"

    def ensure(self, repo: str | Path | None = None) -> "ProjectHome":
        for d in (self.root, self.vault, self.runs, self.worktrees, self.index):
            d.mkdir(parents=True, exist_ok=True)
        meta = self.root / "project.json"
        if repo is not None and not meta.exists():
            meta.write_text(json.dumps({
                "project_id": self.project_id, "repo": str(Path(repo).resolve()),
                "created": datetime.now(timezone.utc).isoformat(), "forge_version": __version__}, indent=2),
                encoding="utf-8")
        return self

    def repo_path(self) -> Path | None:
        meta = self.root / "project.json"
        if meta.exists():
            return Path(json.loads(meta.read_text(encoding="utf-8"))["repo"])
        return None


def project_home(repo: str | Path, home: str | Path | None = None) -> ProjectHome:
    base = Path(home) if home else forge_home()
    pid = project_id_for(repo)
    return ProjectHome(base / "projects" / pid, pid)
