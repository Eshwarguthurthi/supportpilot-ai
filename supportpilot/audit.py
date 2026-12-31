"""Append-only audit log.

Each entry stores the hash of the one before it, so editing or removing an entry
breaks the chain. Database triggers also refuse UPDATE and DELETE.
"""

import hashlib
import json
import sqlite3
from datetime import UTC, datetime

GENESIS = "0" * 64

SCHEMA = """
CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY,
    at TEXT NOT NULL,
    conversation_id TEXT,
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    detail TEXT NOT NULL,
    prev_hash TEXT NOT NULL,
    hash TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit_log
BEGIN SELECT RAISE(ABORT, 'audit log is append-only'); END;
CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit_log
BEGIN SELECT RAISE(ABORT, 'audit log is append-only'); END;
"""


def _digest(prev: str, at: str, conversation_id: str | None, actor: str, action: str, detail: str) -> str:
    payload = json.dumps([prev, at, conversation_id, actor, action, detail], ensure_ascii=False)
    return hashlib.sha256(payload.encode()).hexdigest()


def append(
    conn: sqlite3.Connection, conversation_id: str | None, actor: str, action: str, detail: dict
) -> None:
    """Must run inside a write transaction, so two writers cannot share a prev_hash."""
    row = conn.execute("SELECT hash FROM audit_log ORDER BY id DESC LIMIT 1").fetchone()
    prev = row[0] if row else GENESIS
    at = datetime.now(UTC).isoformat()
    body = json.dumps(detail, ensure_ascii=False, sort_keys=True)
    conn.execute(
        "INSERT INTO audit_log (at, conversation_id, actor, action, detail, prev_hash, hash)"
        " VALUES (?,?,?,?,?,?,?)",
        (at, conversation_id, actor, action, body, prev,
         _digest(prev, at, conversation_id, actor, action, body)),
    )


def verify(conn: sqlite3.Connection) -> int | None:
    """Return the id of the first broken entry, or None when the chain is intact."""
    prev = GENESIS
    for r in conn.execute("SELECT * FROM audit_log ORDER BY id"):
        expected = _digest(prev, r["at"], r["conversation_id"], r["actor"], r["action"], r["detail"])
        if r["prev_hash"] != prev or r["hash"] != expected:
            return r["id"]
        prev = r["hash"]
    return None
