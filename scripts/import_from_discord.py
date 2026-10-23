#!/usr/bin/env python3
"""
TaskBot v2 — Phase 2 one-shot Discord import.

Reads the CURRENT OPEN tasks straight out of Discord using the deployed reader
(taskbot.get_tasks_for_user), so the dedup/ordering is byte-for-byte what the
daily digest produces, and writes them into the new SQLite DB as source='import'.

REQUIRES THE PRE-v2 IMAGE: it imports the Discord reader modules (taskbot,
discord_api) that v2 deletes. Run it in the OLD running taskbot container BEFORE
the v2 redeploy — including the final pre-cutover refresh. It is historical after
cutover (kept for the record; it won't import against the v2 image).

Run INSIDE the taskbot image (where DISCORD_TOKEN et al. are in the env and the
server modules are importable), with the DB on the shared /data volume:

    docker cp import_from_discord.py taskbot:/tmp/
    docker exec -w /app taskbot python /tmp/import_from_discord.py            # real
    docker exec -w /app taskbot python /tmp/import_from_discord.py --dry-run  # preview

Properties:
  * DONE tasks are not imported — the reader only surfaces currently-open tasks
    (completed ones were deleted from / blocklisted out of the active thread).
  * Idempotent — a task is keyed on (owner, lower(trim(text))) across ALL
    statuses and sources. A re-run never duplicates, and never resurrects a task
    that was later completed or soft-deleted in the DB.
  * Safe & reversible — creates/writes only DB_PATH (default /data/tasks.db) and
    a timestamped report file next to it. Nothing in Discord is modified beyond
    the reader's own behaviour (it may unarchive an archived thread, exactly as
    the live digest already does); task_state.json is left untouched.
  * --dry-run previews without writing the DB or a report file.
"""

import argparse
import os
import sqlite3
from datetime import datetime, timezone

import config
import taskbot
import discord_api as discord

DB_PATH = os.environ.get("DB_PATH", "/data/tasks.db")

# config.USERS keys are "Josh"/"JB"/"Zach"; the DB owner column is lowercase.
OWNER_MAP = {"josh": "josh", "jb": "jb", "zach": "zach"}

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


def now_iso():
    return datetime.now(timezone.utc).isoformat()


def init_db(conn):
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.executescript(SCHEMA)
    conn.execute("PRAGMA user_version=1;")
    conn.commit()


def already_present(conn, owner, text):
    row = conn.execute(
        "SELECT 1 FROM tasks WHERE owner=? AND lower(trim(text))=lower(trim(?)) LIMIT 1",
        (owner, text),
    ).fetchone()
    return row is not None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true",
                    help="Preview without writing the DB or a report file.")
    args = ap.parse_args()

    # Connect. On a dry run against a system with no DB yet, use an in-memory DB
    # so we never leave a stray empty tasks.db on disk.
    if args.dry_run and not os.path.exists(DB_PATH):
        conn = sqlite3.connect(":memory:")
        conn.executescript(SCHEMA)
    else:
        conn = sqlite3.connect(DB_PATH)
        if not args.dry_run:
            init_db(conn)

    stamp = now_iso()
    lines = []

    def out(s=""):
        print(s)
        lines.append(s)

    out("=" * 64)
    out(f"TaskBot v2 — Discord import {'(DRY RUN — no writes)' if args.dry_run else ''}")
    out(f"Snapshot taken: {stamp}")
    out(f"DB_PATH: {DB_PATH}")
    out("=" * 64)

    threads = discord.get_all_threads()
    out(f"Discord threads visible: {len(threads)}")
    out("")

    summary = []
    for username in config.USERS:
        owner = OWNER_MAP.get(username.lower())
        if not owner:
            out(f"[skip] no owner mapping for {username!r}")
            continue

        tasks, thread_id, mids, counts = taskbot.get_tasks_for_user(username, threads)

        multi_msgs = sum(1 for c in counts.values() if c > 1)
        total_lines = sum(counts.values())           # every task-line seen (incl. dups)
        collapsed = max(0, total_lines - len(tasks))  # dup task-lines merged away

        imported = skipped = 0
        seen = set()
        imported_rows = []
        for text in tasks:
            norm = text.strip().lower()
            if norm in seen:
                continue
            seen.add(norm)
            if already_present(conn, owner, text):
                skipped += 1
                continue
            if not args.dry_run:
                conn.execute(
                    "INSERT INTO tasks (owner,text,status,source,created_by,created_at,updated_at) "
                    "VALUES (?,?,?,?,?,?,?)",
                    (owner, text.strip(), "open", "import", "import", stamp, stamp),
                )
            imported += 1
            imported_rows.append(text.strip())

        if not args.dry_run:
            conn.commit()

        db_open = conn.execute(
            "SELECT COUNT(*) FROM tasks WHERE owner=? AND status='open'", (owner,)
        ).fetchone()[0]
        summary.append((username, len(tasks), imported, skipped, db_open, thread_id is not None))

        # Per-user listing — numbered in digest order so it can be read against
        # the Discord thread line by line.
        out(f"──── {username} ({owner}) ────")
        if thread_id is None:
            out("  [WARNING] no Discord thread found for this user")
        out(f"  open tasks read from Discord: {len(tasks)}"
            f"  |  multi-task messages: {multi_msgs}"
            f"  |  duplicate task-lines collapsed: {collapsed}")
        out(f"  imported now: {imported}   already in DB (skipped): {skipped}")
        if imported_rows:
            out("  imported tasks (digest order):")
            for i, t in enumerate(imported_rows, 1):
                out(f"    {i:>2}. {t}")
        elif not args.dry_run:
            out("  (nothing new to import — all already present)")
        out("")

    out("==================== SUMMARY ====================")
    out(f"{'User':6} {'Discord-open':>12} {'Imported':>9} {'Skipped':>8} {'DB-open':>8}  thread")
    for u, d, i, s, dbo, tf in summary:
        out(f"{u:6} {d:>12} {i:>9} {s:>8} {dbo:>8}  {'yes' if tf else 'NO-THREAD'}")
    tot_import = conn.execute("SELECT COUNT(*) FROM tasks WHERE source='import'").fetchone()[0]
    out(f"\nRows with source='import' now in DB: {tot_import}")
    out("")
    out("NOTE: point-in-time snapshot. The live system still reads Discord until")
    out("Phase 3 deploys. Re-run this import (idempotent) as the first step of the")
    out("Phase 4 cutover to pick up anything added in Discord since this snapshot.")
    out("=" * 64)

    if not args.dry_run:
        report_path = os.path.join(
            os.path.dirname(DB_PATH) or ".",
            f"import-report-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}.txt",
        )
        try:
            with open(report_path, "w", encoding="utf-8") as f:
                f.write("\n".join(lines) + "\n")
            print(f"\n[report written] {report_path}")
        except Exception as e:
            print(f"\n[warn] could not write report file: {e}")

    conn.close()


if __name__ == "__main__":
    main()
