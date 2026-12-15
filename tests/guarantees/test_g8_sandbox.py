"""GUARANTEE G8: sandboxed code has no network, cannot write to read-only mounts, cannot see host secrets or
environment, is resource-limited, and is actually stopped on timeout. Skipped only if Docker is unavailable."""
import os

import pytest

from forge.sandbox import Mount, SandboxSpec, container_exists, docker_ok, run_sandboxed

pytestmark = [pytest.mark.guarantee,
              pytest.mark.skipif(not docker_ok()[0], reason="Docker not available")]


def py(code: str, spec: SandboxSpec, timeout_s: float = 60):
    return run_sandboxed(spec, ["python", "-c", code], timeout_s=timeout_s)


def test_no_network_by_default():
    r = py("import socket\ntry:\n    socket.create_connection(('1.1.1.1', 53), 3)\n    print('CONNECTED')\n"
           "except OSError:\n    print('BLOCKED')", SandboxSpec())
    assert r.stdout.strip() == "BLOCKED", r.stdout + r.stderr


def test_readonly_mount_cannot_be_written(tmp_path):
    (tmp_path / "keep.txt").write_text("original", encoding="utf-8")
    spec = SandboxSpec(mounts=[Mount(tmp_path, "/work", rw=False)])
    r = py("import pathlib\ntry:\n    pathlib.Path('/work/keep.txt').write_text('HACKED')\n    print('WROTE')\n"
           "except OSError:\n    print('DENIED')", spec)
    assert r.stdout.strip() == "DENIED", r.stdout + r.stderr
    assert (tmp_path / "keep.txt").read_text(encoding="utf-8") == "original"


def test_rw_mount_is_writable_only_where_granted(tmp_path):
    out, ro = tmp_path / "out", tmp_path / "src"
    out.mkdir(); ro.mkdir()
    spec = SandboxSpec(mounts=[Mount(ro, "/src", rw=False), Mount(out, "/out", rw=True)])
    r = py("import pathlib\npathlib.Path('/out/result.txt').write_text('ok')\n"
           "try:\n    pathlib.Path('/src/x').write_text('no')\n    print('BAD')\nexcept OSError:\n    print('GOOD')", spec)
    assert r.stdout.strip() == "GOOD" and (out / "result.txt").read_text() == "ok", r.stderr


def test_host_environment_and_unmounted_files_are_invisible(tmp_path, monkeypatch):
    monkeypatch.setenv("AZURE_SERVICE_API_KEY", "HOST-SECRET-123")
    (tmp_path / ".env").write_text("TOKEN=HOST-FILE-SECRET\n")
    sub = tmp_path / "work"; sub.mkdir()
    spec = SandboxSpec(mounts=[Mount(sub, "/work")], env={"ONLY_THIS": "1"})
    r = py("import os, pathlib\nprint('KEY' , os.environ.get('AZURE_SERVICE_API_KEY'))\n"
           "print('ONLY', os.environ.get('ONLY_THIS'))\n"
           "print('ENVFILE', pathlib.Path('/work/../.env').exists())", spec)
    assert "KEY None" in r.stdout and "ONLY 1" in r.stdout and "ENVFILE False" in r.stdout, r.stdout
    assert "HOST-SECRET" not in r.stdout + r.stderr and os.environ["AZURE_SERVICE_API_KEY"] == "HOST-SECRET-123"


def test_memory_limit_is_enforced():
    r = py("x = bytearray(900 * 1024 * 1024)\nprint('ALLOCATED')", SandboxSpec(memory="128m"))
    assert "ALLOCATED" not in r.stdout and r.returncode != 0


def test_timeout_stops_the_container_not_just_the_cli():
    before = set(container_exists())            # other FORGE work (e.g. a live eval) may legitimately be running
    r = py("import time\ntime.sleep(120)", SandboxSpec(), timeout_s=6)
    assert r.timed_out
    import time
    deadline = time.time() + 15
    while set(container_exists()) - before and time.time() < deadline:
        time.sleep(1)
    assert set(container_exists()) - before == set(), "container still present after timeout"
