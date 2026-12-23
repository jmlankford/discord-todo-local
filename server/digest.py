"""
TaskBot v2 — daily digest, built from the DB.

For each user: read their OPEN tasks from the DB (stable oldest-first order),
snapshot number->task_id into digest_item (so a later "text back a number"
resolves to the exact task even if the list changed), then either send the
numbered list (SMS_ENABLED) or log exactly what it WOULD send (dormant).

Note: the old "zero tasks for everyone => broken Discord read" alarm is gone on
purpose. With the DB as the source of truth there is no silent-read failure to
detect; everyone having zero open tasks is now a legitimate state.
"""

import logging
from datetime import datetime, timezone

import config
import db
from messaging import send_task_sms, format_task_list

log = logging.getLogger("taskbot.digest")


def run_digest(only_user: str = None) -> None:
    log.info("[digest] starting%s", f" (only: {only_user})" if only_user else "")
    sent_at = datetime.now(timezone.utc).isoformat()

    candidates = 0
    total_tasks = 0
    failed = []

    for owner in config.OWNERS:
        username = config.USERNAME_BY_OWNER[owner]
        if only_user and username.lower() != only_user.lower():
            continue

        tasks = db.list_tasks(owner=owner, status="open")
        total_tasks += len(tasks)

        # Snapshot the numbering so reply-to-complete is exact.
        db.snapshot_digest(owner, [(i + 1, t["id"]) for i, t in enumerate(tasks)], sent_at)

        phone = config.USERS[username]["phone"]
        if not phone:
            log.info("[digest] no phone configured for %s; snapshot saved, not sending", username)
            continue
        candidates += 1

        body = format_task_list(username, [(i + 1, t["text"]) for i, t in enumerate(tasks)])
        try:
            sent = send_task_sms(phone, body)
        except Exception:
            # One bad number or send must not cost everyone else their list.
            log.exception("[digest] send to %s failed", username)
            failed.append(username)
            continue
        log.info("[digest] %s: %d task(s) — %s",
                 username, len(tasks), "sent" if sent else "logged (SMS disabled)")

    log.info("[digest] done. %d recipient(s), %d task(s) total.", candidates, total_tasks)
    if failed:
        # Surfaces through main._run_digest_safely, which logs and alerts Josh.
        raise RuntimeError(f"digest not delivered to: {', '.join(failed)}")
