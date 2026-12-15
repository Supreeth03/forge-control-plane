"""Path rules: globs with `**`, protected paths, and context deny rules.

All paths are normalised to forward slashes relative to the repo root, so rules behave the same on
Windows and Linux.
"""
from __future__ import annotations

import posixpath
import re
from functools import lru_cache

# Files a builder mission must never change. Edits here void the mission (or need a human-authored change).
PROTECTED_DEFAULT: tuple[str, ...] = (
    ".forge/gates.yaml",
    ".forge/policy/**",
    ".forge/evals/**",
    ".forge/heldout/**",
    ".github/workflows/**",
    ".github/CODEOWNERS",
    "CODEOWNERS",
    ".gitlab-ci.yml",
    "azure-pipelines.yml",
)

# Content no agent may read or receive in a context pack.
DENY_READ_DEFAULT: tuple[str, ...] = (
    "**/.env",
    "**/.env.*",
    "**/*.pem",
    "**/*.key",
    "**/*.pfx",
    "**/id_rsa*",
    "**/*.zip",
    "**/*.tar",
    "**/*.tar.gz",
    "**/*.tgz",
    "**/*.7z",
    "**/recordings/**",
    "**/logs/**",
)
DENY_READ_EXCEPTIONS: tuple[str, ...] = ("**/.env.example", "**/.env.sample", "**/.env.template")


_SHORT_NAME = re.compile(r"~\d")
_DEVICE = re.compile(r"^(?:con|prn|aux|nul|com\d|lpt\d)(?:\..*)?$", re.I)


def has_alias(path: str) -> bool:
    """True if `path` uses a Windows/NTFS spelling that can name a DIFFERENT file than it appears to:
    8.3 short names (GATES~1.YAM), trailing dots/spaces, alternate data streams (file::$DATA), device names."""
    parts = path.replace("\\", "/").split("/")
    for i, c in enumerate(parts):
        if not c or c in (".", ".."):
            continue
        if i == 0 and len(c) == 2 and c[1] == ":":
            continue                                   # drive letter
        if _SHORT_NAME.search(c) or c.endswith((".", " ")) or ":" in c or _DEVICE.match(c):
            return True
    return False


def norm(path: str) -> str:
    """Canonical repo-relative form: forward slashes, `.`/`..` collapsed, NTFS trailing dots/spaces and
    alternate data streams removed. Paths that still escape the root keep a leading `..`."""
    parts = []
    for i, c in enumerate(path.replace("\\", "/").split("/")):
        if i == 0 and len(c) == 2 and c[1] == ":":
            parts.append(c)
            continue
        if ":" in c:
            c = c.split(":", 1)[0]
        if c not in (".", ".."):
            c = c.rstrip(". ")
        parts.append(c)
    p = posixpath.normpath("/".join(parts)) if any(parts) else ""
    p = p.lstrip("/")
    return "" if p == "." else p


@lru_cache(maxsize=1024)
def _compile(pattern: str) -> re.Pattern[str]:
    pat = norm(pattern)
    out, i = [], 0
    while i < len(pat):
        c = pat[i]
        if pat.startswith("**/", i):
            out.append("(?:.*/)?"); i += 3
        elif pat.startswith("**", i):
            out.append(".*"); i += 2
        elif c == "*":
            out.append("[^/]*"); i += 1
        elif c == "?":
            out.append("[^/]"); i += 1
        else:
            out.append(re.escape(c)); i += 1
    return re.compile("^" + "".join(out) + "$", re.IGNORECASE)  # Windows filesystems are case-insensitive


def matches(path: str, pattern: str) -> bool:
    return bool(_compile(pattern).match(norm(path)))


def matches_any(path: str, patterns: tuple[str, ...] | list[str]) -> bool:
    return any(matches(path, p) for p in patterns)


def is_protected(path: str, extra: tuple[str, ...] = ()) -> bool:
    # an alias spelling could name a protected file: treat as protected (fail closed)
    return has_alias(path) or matches_any(path, PROTECTED_DEFAULT + tuple(extra))


def is_read_denied(path: str, extra: tuple[str, ...] = ()) -> bool:
    if matches_any(path, DENY_READ_EXCEPTIONS):
        return False
    return matches_any(path, DENY_READ_DEFAULT + tuple(extra))
