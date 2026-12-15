"""Security scanners as FORGE evidence sources. Each runs in a container; the code under scan is mounted READ-ONLY.

  gitleaks   secrets in the working tree (and git history when given a repo)       no network
  semgrep    SAST: Python/security-audit rule packs                                network (rule download only)
  pip-audit  SCA on the packages ACTUALLY INSTALLED in the project's test image     network (advisory lookup only)
  npm-audit  SCA for JavaScript lockfiles                                           network (advisory lookup only)

Findings are summarised by severity so gates can say "no new high/critical" and reports can cite counts.
Scanner output files are kept in the run folder; secret VALUES are never copied into summaries.
"""
from __future__ import annotations

import json
import shutil
import tarfile
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

from forge.missions.audit import _git
from forge.sandbox import Mount, SandboxSpec, run_sandboxed

IMAGES = {"gitleaks": "zricethezav/gitleaks:latest", "semgrep": "semgrep/semgrep:latest",
          "node": "node:22-slim"}


@dataclass
class ScanResult:
    tool: str
    ok: bool                       # the scanner itself ran to completion
    counts: dict[str, int] = field(default_factory=dict)
    findings: list[dict] = field(default_factory=list)     # trimmed, secret-free
    note: str = ""
    duration_s: float = 0.0

    def total(self) -> int:
        return sum(self.counts.values())


def export_head(repo: Path, dest: Path, ref: str = "HEAD") -> Path:
    """Clean copy of tracked files at `ref` (no .env, no untracked data): what a scanner or eval should look at."""
    dest.mkdir(parents=True, exist_ok=True)
    tar = dest.parent / f"{dest.name}.tar"
    _git(repo, "archive", ref, "-o", str(tar))
    with tarfile.open(tar) as t:
        t.extractall(dest, filter="data")
    tar.unlink()
    return dest


def _run(image: str, cmd: list[str], src: Path, out: Path, *, network: bool, env: dict | None = None,
         timeout_s: int = 900, workdir: str = "/src"):
    spec = SandboxSpec(image=image, network=network, memory="2g", cpus=2, workdir=workdir, read_only_root=False,
                       env=env or {}, mounts=[Mount(src, "/src", rw=False), Mount(out, "/out", rw=True)])
    return run_sandboxed(spec, cmd, timeout_s=timeout_s)


def gitleaks(src: Path, out: Path) -> ScanResult:
    t0 = time.time()
    r = _run(IMAGES["gitleaks"], ["detect", "--source", "/src", "--no-git", "--report-format", "json",
                                  "--report-path", "/out/gitleaks.json", "--exit-code", "0", "--redact"],
             src, out, network=False, workdir="/src")
    f = out / "gitleaks.json"
    if not f.exists():
        return ScanResult("gitleaks", False, note=(r.stderr or r.stdout)[-300:], duration_s=time.time() - t0)
    rows = json.loads(f.read_text(encoding="utf-8") or "[]")
    findings = [{"rule": x.get("RuleID"), "file": x.get("File"), "line": x.get("StartLine")} for x in rows]  # no values
    return ScanResult("gitleaks", True, {"secret": len(findings)}, findings[:50], duration_s=time.time() - t0)


def semgrep(src: Path, out: Path) -> ScanResult:
    t0 = time.time()
    r = _run(IMAGES["semgrep"], ["semgrep", "scan", "--config", "p/python", "--config", "p/security-audit",
                                 "--metrics", "off", "--json", "--output", "/out/semgrep.json", "--quiet", "/src"],
             src, out, network=True, env={"HOME": "/tmp"}, timeout_s=1200)
    f = out / "semgrep.json"
    if not f.exists():
        return ScanResult("semgrep", False, note=(r.stderr or r.stdout)[-300:], duration_s=time.time() - t0)
    data = json.loads(f.read_text(encoding="utf-8"))
    counts: dict[str, int] = {}
    findings = []
    for x in data.get("results", []):
        sev = (x.get("extra", {}).get("severity") or "INFO").lower()
        counts[sev] = counts.get(sev, 0) + 1
        findings.append({"rule": x.get("check_id", "").split(".")[-1], "severity": sev, "file": x.get("path", "").removeprefix("/src/"),
                         "line": x.get("start", {}).get("line"), "message": (x.get("extra", {}).get("message") or "")[:160]})
    errs = len(data.get("errors", []))
    return ScanResult("semgrep", True, counts, findings[:100], note=f"{errs} scan error(s)" if errs else "",
                      duration_s=time.time() - t0)


def pip_audit(image: str, out: Path) -> ScanResult:
    """Audit the packages installed in the project's own test image (what really runs)."""
    t0 = time.time()
    spec = SandboxSpec(image=image, network=True, memory="2g", read_only_root=False, workdir="/tmp",
                       mounts=[Mount(out, "/out", rw=True)])
    r = run_sandboxed(spec, ["sh", "-c", "pip install -q pip-audit >/dev/null 2>&1 && "
                                         "pip-audit --format json --output /out/pip-audit.json --progress-spinner off "
                                         "|| true"], timeout_s=900)
    f = out / "pip-audit.json"
    if not f.exists():
        return ScanResult("pip-audit", False, note=(r.stderr or r.stdout)[-300:], duration_s=time.time() - t0)
    data = json.loads(f.read_text(encoding="utf-8"))
    findings = []
    for dep in data.get("dependencies", []):
        for v in dep.get("vulns", []):
            findings.append({"package": dep["name"], "version": dep["version"], "id": v["id"],
                             "fix": ",".join(v.get("fix_versions") or []) or None})
    return ScanResult("pip-audit", True, {"vulnerable_dependency_advisories": len(findings)}, findings[:100],
                      note=f"{len(data.get('dependencies', []))} packages audited", duration_s=time.time() - t0)


def npm_audit(src: Path, out: Path) -> ScanResult:
    t0 = time.time()
    lock = next(iter(src.rglob("package-lock.json")), None)
    if lock is None:
        return ScanResult("npm-audit", True, {}, note="no package-lock.json", duration_s=0)
    rel = lock.parent.relative_to(src).as_posix()
    r = _run(IMAGES["node"], ["sh", "-c", f"cd /src/{rel} && npm audit --json > /out/npm-audit.json 2>/dev/null || true"],
             src, out, network=True, timeout_s=600, workdir="/tmp")
    f = out / "npm-audit.json"
    if not f.exists() or not f.read_text(encoding="utf-8").strip():
        return ScanResult("npm-audit", False, note=(r.stderr or r.stdout)[-300:], duration_s=time.time() - t0)
    data = json.loads(f.read_text(encoding="utf-8"))
    meta = (data.get("metadata") or {}).get("vulnerabilities") or {}
    counts = {k: v for k, v in meta.items() if k != "total" and v}
    findings = [{"package": n, "severity": v.get("severity"), "range": v.get("range")}
                for n, v in (data.get("vulnerabilities") or {}).items()]
    return ScanResult("npm-audit", True, counts, findings[:50], duration_s=time.time() - t0)


def scan_repo(repo: Path, out_dir: Path, test_image: str | None = None, tools: tuple[str, ...] = (
        "gitleaks", "semgrep", "pip-audit", "npm-audit")) -> list[ScanResult]:
    out_dir.mkdir(parents=True, exist_ok=True)
    src = Path(tempfile.mkdtemp(prefix="forge-scan-", dir=out_dir)) / "src"
    export_head(repo, src)
    results: list[ScanResult] = []
    try:
        if "gitleaks" in tools:
            results.append(gitleaks(src, out_dir))
        if "semgrep" in tools:
            results.append(semgrep(src, out_dir))
        if "pip-audit" in tools and test_image:
            results.append(pip_audit(test_image, out_dir))
        if "npm-audit" in tools:
            results.append(npm_audit(src, out_dir))
    finally:
        shutil.rmtree(src.parent, ignore_errors=True)
    (out_dir / "summary.json").write_text(json.dumps([r.__dict__ for r in results], indent=1), encoding="utf-8")
    return results
