"""
TaskBot v2 — outbound SMS helpers + the SMS_ENABLED gate.

Two send paths, by design (see the project decision on dormancy scope):

  send_task_sms  — TASK-BOT SMS (daily digest, reply-to-complete confirmations).
                   Gated by config.SMS_ENABLED. When disabled it LOGS the exact
                   message it would send (so correctness is verifiable without
                   spending credits) and sends nothing.

  send_ops_sms   — SWITCHBOARD / operational SMS (incoming-call alerts, voicemail
                   alerts, the customer auto-reply, /sms/send, /sms/alert, crash
                   alerts). NOT gated — the Bloom & Rose phone system stays live.

Both chunk long bodies at newline boundaries (Twilio ~1600 char hard limit).
"""

import logging

import config
from dates import is_overdue, short_date
from sms import get_provider

log = logging.getLogger("taskbot.messaging")

_CHUNK_LIMIT = 1400


def _chunks(body: str) -> list:
    if len(body) <= 1500:
        return [body]
    chunks, current = [], ""
    for line in body.split("\n"):
        candidate = (current + "\n" + line).strip() if current else line
        if len(candidate) > _CHUNK_LIMIT:
            if current:
                chunks.append(current.strip())
            current = line
        else:
            current = candidate
    if current:
        chunks.append(current.strip())
    total = len(chunks)
    if total > 1:
        chunks = [f"({i + 1}/{total})\n{c}" for i, c in enumerate(chunks)]
    return chunks


def _send_raw(to: str, body: str) -> None:
    provider = get_provider()
    for chunk in _chunks(body):
        provider.send(to, chunk)


def send_task_sms(to: str, body: str) -> bool:
    """Gated task-bot SMS. Returns True if actually sent, False if logged-only."""
    if not config.SMS_ENABLED:
        log.info("[sms-disabled] would send task SMS to %s:\n%s", to, body)
        return False
    _send_raw(to, body)
    return True


def send_ops_sms(to: str, body: str) -> None:
    """Ungated switchboard/operational SMS. Always attempts to send."""
    _send_raw(to, body)


def alert_josh(message: str) -> None:
    """
    Operational alert SMS to Josh (system health, not a task list). Ungated and
    best-effort; logged at WARNING either way so it's visible even if the send
    itself fails (e.g. Twilio suspended).
    """
    phone = config.USERS.get("Josh", {}).get("phone", "")
    if not phone:
        log.warning("[alert] no phone for Josh; cannot alert: %s", message)
        return
    try:
        send_ops_sms(phone, message)
        log.warning("[alert] alerted Josh: %s", message)
    except Exception:
        log.exception("[alert] failed to send alert SMS to Josh")


def _due_suffix(due: str, today: str) -> str:
    if not due:
        return ""
    label = "OVERDUE" if is_overdue(due, today) else "due"
    return f" ({label} {short_date(due, today)})"


def format_task_list(username: str, items: list, today: str) -> str:
    """
    Numbered task list for the SMS digest / reply confirmation.
    items = [(number, task), ...]; numbers must match the digest snapshot.
    A task with a due date gets it appended; the added date is never texted.
    """
    if not items:
        return f"Hi {username}! You have no tasks right now — great work! 🎉"
    lines = [f"📋 {username}'s Tasks:"]
    for number, task in items:
        lines.append(f"{number}. {task['text']}{_due_suffix(task['due_date'], today)}")
    lines.append("\nReply with a number to mark a task complete.")
    return "\n".join(lines)
