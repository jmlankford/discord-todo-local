"""
TaskBot v2 — SQLite data layer (the single source of truth).

The server is the ONLY writer; the web UI reaches these operations through the
server's /api/* endpoints (see tasks_api.py). We open a short-lived connection
per call (WAL + busy_timeout) so the server's own threads — Flask request
handlers, the APScheduler job, reply threads — never collide on one connection.

Soft delete: status='deleted' + deleted_at; the row is never dropped except by
the explicit admin purge (hard-deletes status='deleted' older than N days).
"""

import os
import sqlite3
import threading
from datetime import datetime, timedelta, timezone

import config

OWNERS = config.OWNERS
_init_lock = threading.Lock()
_initialized = False

SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    owner        TEXT NOT NULL CHECK (owner IN ('josh','jb','zach')),
    text         TEXT NOT NULL,
    status       TEXT NOT NULL DEFAULT 'open'
                     CHECK (status IN ('open','done','deleted')),
    source       TEXT NOT NULL CHECK (source IN ('web','sms','import')),
    created_by   TEXT,
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL,
    completed_at TEXT,
    deleted_at   TEXT
);
CREATE INDEX IF NOT EXISTS idx_tasks_owner_status ON tasks(owner, status);

CREATE TABLE IF NOT EXISTS digest_item (
    owner    TEXT NOT NULL,
    position INTEGER NOT NULL,
    task_id  INTEGER NOT NULL REFERENCES tasks(id),
    sent_at  TEXT NOT NULL,
    PRIMARY KEY (owner, position)
);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(config.DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=5000;")
    conn.execute("PRAGMA foreign_keys=ON;")
    return conn


def init_db() -> None:
    """Create the schema if needed and set WAL. Safe to call repeatedly."""
    global _initialized
    with _init_lock:
        os.makedirs(os.path.dirname(config.DB_PATH) or ".", exist_ok=True)
        conn = _connect()
        try:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.executescript(SCHEMA)
            if conn.execute("PRAGMA user_version").fetchone()[0] == 0:
                conn.execute("PRAGMA user_version=1;")
            conn.commit()
        finally:
            conn.close()
        _initialized = True


def _valid_owner(owner: str) -> str:
    o = config.owner_of(owner)
    if not o:
        raise ValueError(f"invalid owner: {owner!r}")
    return o


# ── Reads ─────────────────────────────────────────────────────────────────────

def _row_to_dict(r: sqlite3.Row) -> dict:
    return {k: r[k] for k in r.keys()}


def list_tasks(owner: str = None, status: str = "open") -> list:
    """Tasks filtered by owner/status, ordered oldest-first (stable digest order)."""
    q = "SELECT * FROM tasks WHERE 1=1"
    args = []
    if owner:
        q += " AND owner=?"
        args.append(_valid_owner(owner))
    if status and status != "all":
        q += " AND status=?"
        args.append(status)
    q += " ORDER BY created_at, id"
    conn = _connect()
    try:
        return [_row_to_dict(r) for r in conn.execute(q, args).fetchall()]
    finally:
        conn.close()


def list_grouped(status: str = "open") -> dict:
    """{owner: [task, ...]} for every owner (empty list if none)."""
    out = {o: [] for o in OWNERS}
    for t in list_tasks(status=status):
        out.setdefault(t["owner"], []).append(t)
    return out


def get_task(task_id: int) -> dict:
    conn = _connect()
    try:
        r = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        return _row_to_dict(r) if r else None
    finally:
        conn.close()


# ── Writes ──────────────────────────────────────────────────────────────────

def add_task(owner: str, text: str, source: str = "web", created_by: str = None) -> int:
    owner = _valid_owner(owner)
    text = (text or "").strip()
    if not text:
        raise ValueError("task text is empty")
    if source not in ("web", "sms", "import"):
        raise ValueError(f"invalid source: {source!r}")
    now = _now()
    conn = _connect()
    try:
        cur = conn.execute(
            "INSERT INTO tasks (owner,text,status,source,created_by,created_at,updated_at) "
            "VALUES (?,?,?,?,?,?,?)",
            (owner, text, "open", source, created_by or source, now, now),
        )
        conn.commit()
        return cur.lastrowid
    finally:
        conn.close()


def edit_task(task_id: int, text: str = None, owner: str = None) -> bool:
    sets, args = [], []
    if text is not None:
        text = text.strip()
        if not text:
            raise ValueError("task text is empty")
        sets.append("text=?")
        args.append(text)
    if owner is not None:
        sets.append("owner=?")
        args.append(_valid_owner(owner))
    if not sets:
        return False
    sets.append("updated_at=?")
    args.append(_now())
    args.append(task_id)
    conn = _connect()
    try:
        cur = conn.execute(f"UPDATE tasks SET {', '.join(sets)} WHERE id=?", args)
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


def complete_task(task_id: int) -> bool:
    now = _now()
    conn = _connect()
    try:
        cur = conn.execute(
            "UPDATE tasks SET status='done', completed_at=?, updated_at=? "
            "WHERE id=? AND status='open'",
            (now, now, task_id),
        )
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


def soft_delete_task(task_id: int) -> bool:
    now = _now()
    conn = _connect()
    try:
        cur = conn.execute(
            "UPDATE tasks SET status='deleted', deleted_at=?, updated_at=? "
            "WHERE id=? AND status!='deleted'",
            (now, now, task_id),
        )
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


def purge_deleted(older_than_days: int = 30) -> int:
    """Hard-delete rows soft-deleted more than N days ago. Returns count removed."""
    cutoff = (datetime.now(timezone.utc) - timedelta(days=older_than_days)).isoformat()
    where = ("status='deleted' AND deleted_at IS NOT NULL AND deleted_at < ?")
    conn = _connect()
    try:
        # Clear any lingering digest snapshot rows that still reference these tasks
        # first, or the FK (digest_item.task_id -> tasks.id) blocks the delete. A
        # stale snapshot can outlive a soft-delete if the digest hasn't run since.
        conn.execute(
            f"DELETE FROM digest_item WHERE task_id IN (SELECT id FROM tasks WHERE {where})",
            (cutoff,),
        )
        cur = conn.execute(f"DELETE FROM tasks WHERE {where}", (cutoff,))
        conn.commit()
        return cur.rowcount
    finally:
        conn.close()


# ── Digest snapshot (number -> task, for reply-to-complete) ───────────────────

def snapshot_digest(owner: str, positions: list, sent_at: str = None) -> None:
    """Replace the digest snapshot for owner. positions = [(position, task_id), ...]."""
    owner = _valid_owner(owner)
    sent_at = sent_at or _now()
    conn = _connect()
    try:
        conn.execute("DELETE FROM digest_item WHERE owner=?", (owner,))
        conn.executemany(
            "INSERT INTO digest_item (owner,position,task_id,sent_at) VALUES (?,?,?,?)",
            [(owner, pos, tid, sent_at) for pos, tid in positions],
        )
        conn.commit()
    finally:
        conn.close()


def resolve_digest(owner: str, position: int) -> int:
    conn = _connect()
    try:
        r = conn.execute(
            "SELECT task_id FROM digest_item WHERE owner=? AND position=?",
            (_valid_owner(owner), position),
        ).fetchone()
        return r["task_id"] if r else None
    finally:
        conn.close()


def open_digest_items(owner: str) -> list:
    """
    [(position, task), ...] for every open task the owner has, keeping the
    numbers from the last digest. Open tasks the digest never listed get the
    next unused numbers, saved to the snapshot so they can be replied to.
    Numbers never shift between digests, so any list already texted stays valid.
    """
    owner = _valid_owner(owner)
    tasks = list_tasks(owner=owner, status="open")
    conn = _connect()
    try:
        conn.execute("BEGIN IMMEDIATE")   # two replies at once must not reuse a number
        rows = conn.execute(
            "SELECT position, task_id FROM digest_item WHERE owner=?", (owner,)
        ).fetchall()
        position = {r["task_id"]: r["position"] for r in rows}
        last = max(position.values(), default=0)
        now = _now()
        for t in tasks:
            if t["id"] not in position:
                last += 1
                position[t["id"]] = last
                conn.execute(
                    "INSERT INTO digest_item (owner,position,task_id,sent_at) VALUES (?,?,?,?)",
                    (owner, last, t["id"], now),
                )
        conn.commit()
    finally:
        conn.close()
    return sorted(((position[t["id"]], t) for t in tasks), key=lambda item: item[0])


def has_digest(owner: str) -> bool:
    conn = _connect()
    try:
        r = conn.execute(
            "SELECT 1 FROM digest_item WHERE owner=? LIMIT 1", (_valid_owner(owner),)
        ).fetchone()
        return r is not None
    finally:
        conn.close()
