"""
TaskBot v2 — reply-to-complete, rebuilt against the DB.

A user texts back one or more numbers; each number is resolved via the last
digest snapshot (digest_item) to a task id, which is marked done. An updated
list is texted back with the SAME numbers, so a follow-up reply is never
resolved against a different numbering than the one the user is looking at.

Dormancy: when SMS_ENABLED is false the handler PARSES and LOGS what it would do
but makes no DB change and sends nothing — a clean no-op, so it's ready the day
SMS is re-enabled, whatever provider is behind the adapter. (In practice no one
texts while the number is dormant, but inbound webhooks still arrive and must
not error.)
"""

import logging
import re

import config
import db
from messaging import send_task_sms, format_task_list

log = logging.getLogger("taskbot.reply")

# "3", "2 5 6", "2,5", "2, 5". Shared with the /sms router in voice.py.
NUMBERS_ONLY = re.compile(r"\s*[0-9]+(?:[\s,]+[0-9]+)*[\s,.]*")


def handle_reply(from_number: str, body: str) -> None:
    if from_number and not from_number.startswith("+"):
        from_number = "+" + from_number

    username = config.PHONE_TO_USER.get(from_number)
    if not username:
        log.info("[reply] message from unknown number — ignoring")
        return
    owner = config.owner_of(username)

    # dict.fromkeys drops repeats ("2 2") but keeps the order typed.
    body = body or ""
    nums = list(dict.fromkeys(re.findall(r"[0-9]+", body))) if NUMBERS_ONLY.fullmatch(body) else []
    if not nums:
        send_task_sms(from_number, "Reply with number(s) to complete tasks (e.g. '3' or '2 5 6').")
        return

    if not db.has_digest(owner):
        send_task_sms(from_number, "No active task list found. Your list arrives between 6:30–8:30 PM!")
        return

    # Resolve every number against the snapshot before acting on any.
    resolved, invalid = [], []
    for n in nums:
        tid = db.resolve_digest(owner, int(n))
        task = db.get_task(tid) if tid else None
        # Must still be this owner's OPEN task — it may have been completed or
        # reassigned to someone else since the digest snapshot was taken.
        if task and task["status"] == "open" and task["owner"] == owner:
            resolved.append((n, tid, task["text"]))
        else:
            invalid.append(n)

    if invalid:
        valid = [str(pos) for pos, _ in db.open_digest_items(owner)]
        hint = f"Open task numbers: {', '.join(valid)}." if valid else "You have no open tasks."
        send_task_sms(from_number, f"No open task(s) #{', '.join(invalid)}. Nothing was changed. {hint}")
        return

    if not config.SMS_ENABLED:
        log.info("[reply][sms-disabled] would complete #%s for %s (no DB change while dormant)",
                 ", ".join(n for n, _, _ in resolved), username)
        return

    for n, tid, text in resolved:
        if db.complete_task(tid):
            log.info("[reply] %s completed #%s: %s", username, n, text)

    items = db.open_digest_items(owner)
    send_task_sms(from_number, format_task_list(username, [(pos, t["text"]) for pos, t in items]))
