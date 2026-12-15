"""GUARANTEE G2: any modification, deletion, reordering or truncation of the ledger is detected."""
import sqlite3

import pytest

from forge.ledger.ledger import Ledger

pytestmark = pytest.mark.guarantee


@pytest.fixture
def led(tmp_path):
    path = tmp_path / "ledger.sqlite"
    with Ledger(path) as lg:
        for i in range(1, 8):
            lg.append("evidence", "runner:pytest", "VL-23", {"i": i, "failed": 0})
        head = lg.head()
    return path, head


def _raw(path):
    db = sqlite3.connect(path)
    db.execute("DROP TRIGGER entries_no_update")   # attacker with file access bypasses SQL guards
    db.execute("DROP TRIGGER entries_no_delete")
    return db


def test_clean_ledger_verifies(led):
    path, head = led
    with Ledger(path) as lg:
        r = lg.verify(expected_head=head)
    assert r.ok and r.entries == 7


def test_sql_guards_refuse_update_and_delete(led):
    path, _ = led
    db = sqlite3.connect(path)
    with pytest.raises(sqlite3.DatabaseError):
        db.execute("UPDATE entries SET payload='{}' WHERE seq=3")
    with pytest.raises(sqlite3.DatabaseError):
        db.execute("DELETE FROM entries WHERE seq=3")


def test_modified_payload_detected(led):
    path, _ = led
    db = _raw(path)
    db.execute("""UPDATE entries SET payload='{"failed":3,"i":4}' WHERE seq=4"""); db.commit(); db.close()
    with Ledger(path) as lg:
        r = lg.verify()
    assert not r.ok and r.first_bad_seq == 4


def test_modified_actor_detected(led):
    path, _ = led
    db = _raw(path)
    db.execute("UPDATE entries SET actor='human:alice' WHERE seq=2"); db.commit(); db.close()
    with Ledger(path) as lg:
        assert lg.verify().first_bad_seq == 2


def test_deleted_middle_entry_detected(led):
    path, _ = led
    db = _raw(path)
    db.execute("DELETE FROM entries WHERE seq=3"); db.commit(); db.close()
    with Ledger(path) as lg:
        r = lg.verify()
    assert not r.ok and r.first_bad_seq == 4


def test_rehashed_forgery_detected_by_next_link(led):
    """Attacker edits entry 3 AND recomputes its own hash: entry 4's prev_hash link still breaks."""
    from forge.ledger.ledger import _entry_hash
    path, _ = led
    db = _raw(path)
    seq, ts, kind, actor, subject, payload, ikey, prev, h = db.execute(
        "SELECT seq, ts, kind, actor, subject, payload, idempotency_key, prev_hash, hash FROM entries WHERE seq=3"
    ).fetchone()
    payload = '{"failed":0,"i":999}'
    db.execute("UPDATE entries SET payload=?, hash=? WHERE seq=3",
               (payload, _entry_hash(seq, ts, kind, actor, subject, payload, ikey, prev)))
    db.commit(); db.close()
    with Ledger(path) as lg:
        r = lg.verify()
    assert not r.ok and r.first_bad_seq == 4


def test_truncated_tail_detected_with_checkpoint(led):
    path, head = led
    db = _raw(path)
    db.execute("DELETE FROM entries WHERE seq >= 6"); db.commit(); db.close()
    with Ledger(path) as lg:
        assert lg.verify().ok                       # chain alone cannot see tail truncation (documented)
        assert not lg.verify(expected_head=head).ok  # the external checkpoint can


def test_idempotent_append(tmp_path):
    with Ledger(tmp_path / "l.sqlite") as lg:
        a = lg.append("stage.completed", "system:engine", "VL-1", {"stage": "build"}, idempotency_key="k1")
        b = lg.append("stage.completed", "system:engine", "VL-1", {"stage": "build"}, idempotency_key="k1")
        assert a.seq == b.seq and len(lg.entries()) == 1


def test_full_suffix_rewrite_needs_external_checkpoint(led):
    """Attacker edits entry 3 and re-hashes 3..7. The chain alone CANNOT see this (documented limitation);
    only the externally stored head checkpoint can."""
    from forge.ledger.ledger import _entry_hash
    path, head = led
    db = _raw(path)
    rows = db.execute("SELECT seq, ts, kind, actor, subject, payload, idempotency_key, prev_hash FROM entries "
                      "WHERE seq >= 3 ORDER BY seq").fetchall()
    prev = db.execute("SELECT hash FROM entries WHERE seq = 2").fetchone()[0]
    for seq, ts, kind, actor, subject, payload, ikey, _ in rows:
        if seq == 3:
            payload = '{"failed":0,"i":999}'
        h = _entry_hash(seq, ts, kind, actor, subject, payload, ikey, prev)
        db.execute("UPDATE entries SET payload=?, prev_hash=?, hash=? WHERE seq=?", (payload, prev, h, seq))
        prev = h
    db.commit(); db.close()
    with Ledger(path) as lg:
        assert lg.verify().ok                        # limitation: undetectable without a checkpoint
        assert not lg.verify(expected_head=head).ok  # detected with one
