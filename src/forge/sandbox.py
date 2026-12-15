"""Container sandbox: run untrusted work (agent-written code, test suites) with hard limits.

Defaults are deliberately strict; callers must opt IN to anything weaker:
  * no network (`--network none`)            * all Linux capabilities dropped, no-new-privileges
  * read-only root filesystem + tmpfs /tmp   * memory / CPU / process-count limits
  * only explicitly listed host folders are mounted (read-only unless `rw=True`)
  * environment is exactly what the caller passes (host environment is never inherited)
  * on timeout the CONTAINER is killed (killing the docker CLI alone would leave it running)

Production replacement: the same interface on ephemeral container/microVM fleets (gVisor/Firecracker, ACI/ACA jobs).
"""
from __future__ import annotations

import subprocess
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from forge.procs import ProcResult, run_tree


@dataclass(frozen=True)
class Mount:
    host: Path
    container: str
    rw: bool = False


@dataclass
class SandboxSpec:
    image: str = "python:3.12-slim"
    network: bool = False
    memory: str = "2g"
    cpus: float = 2.0
    pids: int = 512
    workdir: str = "/work"
    user: str | None = None          # e.g. "65534:65534" (nobody) for extra isolation
    read_only_root: bool = True      # apps that write caches/data next to their code opt OUT explicitly
    env: dict[str, str] = field(default_factory=dict)
    mounts: list[Mount] = field(default_factory=list)


def docker_ok() -> tuple[bool, str]:
    try:
        r = subprocess.run(["docker", "info", "--format", "{{.ServerVersion}}"], capture_output=True, text=True,
                           timeout=20)
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, f"docker not usable: {e}"
    return (r.returncode == 0, r.stdout.strip() or r.stderr.strip()[:200])


def docker_command(spec: SandboxSpec, cmd: list[str], name: str) -> list[str]:
    args = ["docker", "run", "--rm", "--name", name,
            "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
            "--memory", spec.memory, "--cpus", str(spec.cpus), "--pids-limit", str(spec.pids),
            "-w", spec.workdir]
    if spec.read_only_root:
        args += ["--read-only", "--tmpfs", "/tmp:rw,size=512m"]
    if not spec.network:
        args += ["--network", "none"]
    if spec.user:
        args += ["--user", spec.user]
    for m in spec.mounts:
        args += ["-v", f"{Path(m.host).resolve()}:{m.container}:{'rw' if m.rw else 'ro'}"]
    for k, v in spec.env.items():
        args += ["-e", f"{k}={v}"]
    return args + [spec.image] + cmd


def run_sandboxed(spec: SandboxSpec, cmd: list[str], timeout_s: float = 600) -> ProcResult:
    name = f"forge-{uuid.uuid4().hex[:12]}"
    r = run_tree(docker_command(spec, cmd, name), timeout_s=timeout_s)
    if r.timed_out:
        subprocess.run(["docker", "kill", name], capture_output=True)   # the CLI was killed; stop the container too
        subprocess.run(["docker", "rm", "-f", name], capture_output=True)
    return r


def container_exists(name_prefix: str = "forge-") -> list[str]:
    r = subprocess.run(["docker", "ps", "-a", "--filter", f"name={name_prefix}", "--format", "{{.Names}}"],
                       capture_output=True, text=True)
    return [n for n in r.stdout.split() if n]
