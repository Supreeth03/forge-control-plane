"""Run external commands so that a timeout or cancel kills the WHOLE process tree.

`subprocess.run(timeout=...)` kills only the direct child. Test suites and agents often spawn servers
(uvicorn, browsers, language servers) that then outlive the run, hold ports, and poison the next run.
FORGE learned this on its first real repository; every external command goes through here.
"""
from __future__ import annotations

import os
import signal
import subprocess
import sys
from dataclasses import dataclass


@dataclass
class ProcResult:
    returncode: int
    stdout: str
    stderr: str
    timed_out: bool


def kill_tree(pid: int) -> None:
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)
    else:
        try:
            os.killpg(os.getpgid(pid), signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass


def run_tree(args: list[str] | str, *, cwd=None, env=None, timeout_s: float | None = None,
             input_text: str | None = None, shell: bool = False) -> ProcResult:
    kwargs: dict = {}
    if sys.platform == "win32":
        kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    p = subprocess.Popen(args, cwd=cwd, env=env, shell=shell, text=True, encoding="utf-8", errors="replace",
                         stdin=subprocess.PIPE if input_text is not None else subprocess.DEVNULL,
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, **kwargs)
    try:
        out, err = p.communicate(input=input_text, timeout=timeout_s)
        return ProcResult(p.returncode, out or "", err or "", False)
    except subprocess.TimeoutExpired:
        kill_tree(p.pid)
        try:
            out, err = p.communicate(timeout=30)
        except subprocess.TimeoutExpired:
            out, err = "", ""
        return ProcResult(-9, out or "", (err or "") + "\n[FORGE] timed out: process tree killed", True)
