"""Evidence ledger: an append-only, hash-chained log of everything FORGE and its agents did.

Each entry stores the hash of the previous entry, so changing, deleting or reordering any past entry
breaks every hash after it (`verify()` reports the first broken entry). Deleting entries from the *end*
cannot be seen by the chain alone, so callers keep the latest `head()` somewhere else (a report, a signed
checkpoint, the tracker) and pass it to `verify(expected_head=...)`.

SQLite triggers also refuse UPDATE/DELETE through normal SQL. That is a convenience, not the security
boundary: someone can always edit the file directly, which is exactly what the hash chain detects.

Production replacement: the same interface on Postgres + WORM storage, with signed checkpoints (KMS).
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

GENESIS = "0" * 64

_SCHEMA = """
CREATE TABLE IF NOT EXISTS entries (
    seq             INTEGER PRIMARY KEY,
    ts              TEXT NOT NULL,
    kind            TEXT NOT NULL,
    actor           TEXT NOT NULL,
    subject         TEXT NOT NULL,
    payload         TEXT NOT NULL,
    idempotency_key TEXT UNIQUE,
    prev_hash       TEXT NOT NULL,
    hash            TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS entries_no_update BEFORE UPDATE ON entries
BEGIN SELECT RAISE(ABORT, 'ledger is append-only'); END;
CREATE TRIGGER IF NOT EXISTS entries_no_delete BEFORE DELETE ON entries
BEGIN SELECT RAISE(ABORT, 'ledger is append-only'); END;
"""


def _canonical(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def _entry_hash(seq: int, ts: str, kind: str, actor: str, subject: str, payload: str,
                idempotency_key: str | None, prev_hash: str) -> str:
    material = _canonical([seq, ts, kind, actor, subject, payload, idempotency_key, prev_hash])
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class Entry:
    seq: int
    ts: str
    kind: str
    actor: str
    subject: str
    payload: dict[str, Any]
    idempotency_key: str | None
    prev_hash: str
    hash: str


@dataclass(frozen=True)
class VerifyResult:
    ok: bool
    entries: int
    head: str
    first_bad_seq: int | None = None
    problem: str | None = None


class Ledger:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(self.path, isolation_level=None)  # autocommit; explicit txns below
        self._db.executescript(_SCHEMA)

    def close(self) -> None:
        self._db.close()

    def __enter__(self) -> "Ledger":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # ------------------------------------------------------------------ write
    def append(self, kind: str, actor: str, subject: str, payload: dict[str, Any] | None = None,
               idempotency_key: str | None = None) -> Entry:
        """Append one entry. With an idempotency key, a repeated append returns the existing entry
        instead of writing a duplicate (makes durable-workflow steps safe to re-run)."""
        payload_s = _canonical(payload or {})
        self._db.execute("BEGIN IMMEDIATE")
        try:
            if idempotency_key is not None:
                row = self._db.execute("SELECT * FROM entries WHERE idempotency_key = ?",
                                       (idempotency_key,)).fetchone()
                if row:
                    self._db.execute("COMMIT")
                    return self._row(row)
            last = self._db.execute("SELECT seq, hash FROM entries ORDER BY seq DESC LIMIT 1").fetchone()
            seq, prev = (last[0] + 1, last[1]) if last else (1, GENESIS)
            ts = datetime.now(timezone.utc).isoformat()
            h = _entry_hash(seq, ts, kind, actor, subject, payload_s, idempotency_key, prev)
            self._db.execute(
                "INSERT INTO entries (seq, ts, kind, actor, subject, payload, idempotency_key, prev_hash, hash) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (seq, ts, kind, actor, subject, payload_s, idempotency_key, prev, h))
            self._db.execute("COMMIT")
        except BaseException:
            self._db.execute("ROLLBACK")
            raise
        return Entry(seq, ts, kind, actor, subject, json.loads(payload_s), idempotency_key, prev, h)

    # ------------------------------------------------------------------ read
    def entries(self, subject: str | None = None, kind: str | None = None) -> list[Entry]:
        q, args = "SELECT * FROM entries", []
        cond = []
        if subject is not None:
            cond.append("subject = ?"); args.append(subject)
        if kind is not None:
            cond.append("kind = ?"); args.append(kind)
        if cond:
            q += " WHERE " + " AND ".join(cond)
        return [self._row(r) for r in self._db.execute(q + " ORDER BY seq", args)]

    def head(self) -> str:
        row = self._db.execute("SELECT hash FROM entries ORDER BY seq DESC LIMIT 1").fetchone()
        return row[0] if row else GENESIS

    def verify(self, expected_head: str | None = None) -> VerifyResult:
        prev, n, expected_seq = GENESIS, 0, 1
        for r in self._db.execute(
                "SELECT seq, ts, kind, actor, subject, payload, idempotency_key, prev_hash, hash "
                "FROM entries ORDER BY seq"):
            seq, ts, kind, actor, subject, payload, ikey, prev_hash, h = r
            if seq != expected_seq:
                return VerifyResult(False, n, prev, seq, f"sequence gap: expected {expected_seq}, found {seq}")
            if prev_hash != prev:
                return VerifyResult(False, n, prev, seq, "previous-hash link broken (entry removed or reordered)")
            if _entry_hash(seq, ts, kind, actor, subject, payload, ikey, prev_hash) != h:
                return VerifyResult(False, n, prev, seq, "entry content does not match its hash (modified)")
            prev, n, expected_seq = h, n + 1, expected_seq + 1
        if expected_head is not None and prev != expected_head:
            return VerifyResult(False, n, prev, None,
                                "head does not match the recorded checkpoint (entries truncated or replaced)")
        return VerifyResult(True, n, prev)

    @staticmethod
    def _row(r: tuple) -> Entry:
        seq, ts, kind, actor, subject, payload, ikey, prev_hash, h = r
        return Entry(seq, ts, kind, actor, subject, json.loads(payload), ikey, prev_hash, h)
