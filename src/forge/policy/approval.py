"""Human approval through an interactive terminal.

Why a terminal challenge: FORGE's agents run headless (no TTY) under the same OS account as the developer,
so the OS user name alone cannot prove a human approved. An approval therefore requires:
  1. an interactive terminal on stdin AND stdout (headless agent processes have neither);
  2. retyping a random one-time code shown on screen (defeats scripted "y\\n" piping into a pseudo-TTY).

This is a POC-grade human-presence check, not cryptographic identity. Production replaces it with the
identity provider (Entra ID / GitHub environment reviewers with prevent-self-review) behind the same
`Approver` interface. The MCP face never exposes approval to agents.
"""
from __future__ import annotations

import getpass
import os
import secrets
import sys
import threading
from dataclasses import dataclass
from typing import Callable, TextIO

ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"  # no look-alike characters


class ApprovalRefused(Exception):
    pass


def popup_code(code: str) -> None:
    """Show the one-time code in a native dialog: a separate channel from the terminal. A process that drives a
    pseudo-terminal (an agent) can read the terminal but not this window. Windows only; best effort."""
    if sys.platform != "win32":
        raise ApprovalRefused("no out-of-band channel available on this platform")
    import ctypes
    threading.Thread(target=lambda: ctypes.windll.user32.MessageBoxW(0, f"FORGE approval code:\n\n{code}",
                                                                      "FORGE approval", 0x40), daemon=True).start()


@dataclass(frozen=True)
class HumanApproval:
    approver: str
    decision: str
    method: str = "tty-challenge"


def _isatty(stream: TextIO) -> bool:
    try:
        return stream.isatty()
    except (AttributeError, ValueError):
        return False


def request_tty_approval(summary: str, decision: str = "approve", *,
                         stdin: TextIO | None = None, stdout: TextIO | None = None,
                         read: Callable[[str], str] | None = None,
                         out_of_band: Callable[[str], None] | None = None) -> HumanApproval:
    """`out_of_band`: show the code on a separate channel (popup) instead of the terminal."""
    if os.environ.get("FORGE_AGENT"):
        raise ApprovalRefused("approval is refused inside an agent process (FORGE_AGENT is set)")
    stdin = stdin or sys.stdin
    stdout = stdout or sys.stdout
    if not (_isatty(stdin) and _isatty(stdout)):
        raise ApprovalRefused("approval requires an interactive terminal (no TTY detected: headless/agent context)")
    code = "".join(secrets.choice(ALPHABET) for _ in range(6))
    if out_of_band is not None:
        out_of_band(code)
        shown = "Type the code shown in the popup window to confirm: "
    else:
        shown = f"Type this code to confirm: {code}\n"
    stdout.write(f"\n=== HUMAN APPROVAL REQUIRED ===\n{summary}\nDecision: {decision.upper()}\n{shown}> ")
    stdout.flush()
    answer = (read or (lambda _p: stdin.readline()))("").strip().upper()
    if answer != code:
        raise ApprovalRefused("confirmation code did not match; nothing recorded")
    return HumanApproval(approver=f"human:{getpass.getuser()}", decision=decision)
