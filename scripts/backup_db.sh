#!/bin/bash
# ============================================================================
# taskbot-db-backup — nightly off-container backup of the TaskBot SQLite DB.
#
# Uses SQLite's ONLINE backup API (sqlite3 conn.backup) via the running taskbot
# container, NOT a raw cp of a live WAL database, so the snapshot is always
# internally consistent even mid-write. Snapshots are gzipped into the existing
# Bloom & Rose backup share and rotated 14 days, matching the darkrose-content
# backup convention (timestamped files, LAST_SUCCESS marker, loud ntfy on fail).
#
# Install as an Unraid User Script on a nightly (daily) schedule, e.g. 3:15 AM.
# ============================================================================
set -uo pipefail
export PATH="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"

CONTAINER="taskbot"
DB_IN_CONTAINER="/data/tasks.db"
STAGE_IN_CONTAINER="/data/.db-backup-staging.db"   # on the shared /data volume

DEST="/mnt/user/br-backups"
STAMP="$(date +%Y%m%d-%H%M%S)"
OUT="$DEST/taskbot-db-$STAMP.sqlite.gz"
LOG="$DEST/taskbot-db-backup.log"
NTFY="http://192.168.1.165:4455/bloomsync"
KEEP_DAYS=14

mkdir -p "$DEST"
log(){ echo "[$(date '+%F %T')] $*" >> "$LOG"; }
alert(){
  log "ALERT: $1"
  curl -fsS -m 15 -H "Title: TaskBot DB backup FAILED" -H "Priority: high" -H "Tags: rotating_light" \
       -d "$1" "$NTFY" >/dev/null 2>&1 || log "  (ntfy POST itself also failed)"
}

log "----- backup start ($STAMP) -----"

# 0) Container must be running.
if ! docker inspect -f '{{.State.Running}}' "$CONTAINER" 2>/dev/null | grep -q true; then
  alert "container '$CONTAINER' is not running; no snapshot this run ($STAMP)."
  exit 1
fi

# 1) Online backup into a staging file on the shared volume (host sees it too).
if ! docker exec "$CONTAINER" python -c "
import sqlite3, sys
src = sqlite3.connect('$DB_IN_CONTAINER')
dst = sqlite3.connect('$STAGE_IN_CONTAINER')
with dst:
    src.backup(dst)
dst.close(); src.close()
" >>"$LOG" 2>&1; then
  alert "sqlite online backup failed inside the container ($STAMP)."
  exit 1
fi

HOST_STAGE="/mnt/user/appdata/taskbot/data/.db-backup-staging.db"
if [ ! -s "$HOST_STAGE" ]; then
  alert "staging snapshot missing or empty ($STAMP)."
  exit 1
fi

# 2) Sanity-gate: a valid SQLite snapshot answers an integrity check 'ok'.
INTEG="$(docker exec "$CONTAINER" python -c "
import sqlite3
print(sqlite3.connect('$STAGE_IN_CONTAINER').execute('PRAGMA integrity_check').fetchone()[0])
" 2>>"$LOG")"
if [ "$INTEG" != "ok" ]; then
  alert "integrity_check on the snapshot was '$INTEG' (not ok); NOT archiving ($STAMP)."
  rm -f "$HOST_STAGE"
  exit 1
fi

# 3) Compress into the backup share.
if ! gzip -c "$HOST_STAGE" > "$OUT"; then
  alert "gzip of the snapshot failed ($STAMP)."
  rm -f "$HOST_STAGE"
  exit 1
fi
rm -f "$HOST_STAGE"
SZ="$(du -h "$OUT" | cut -f1)"

# 4) Rotate: keep KEEP_DAYS of snapshots.
find "$DEST" -maxdepth 1 -name 'taskbot-db-*.sqlite.gz' -mtime +"$KEEP_DAYS" -delete

# 5) Success marker + log line.
echo "$STAMP" > "$DEST/taskbot-db.LAST_SUCCESS"
COUNT="$(find "$DEST" -maxdepth 1 -name 'taskbot-db-*.sqlite.gz' | wc -l)"
log "OK: taskbot-db-$STAMP.sqlite.gz ($SZ) — integrity=ok, snapshots kept=$COUNT."
