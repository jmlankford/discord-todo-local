"""
TaskBot v2 — Configuration
All values loaded from environment variables. See .env.example.
Never hardcode secrets here.

Discord is gone: the SQLite DB is the single source of truth. The SMS/voice
switchboard stays, with task-bot SMS gated behind SMS_ENABLED.
"""

import os


def _bool(name: str, default: bool = False) -> bool:
    v = os.environ.get(name)
    if v is None:
        return default
    return v.strip().lower() in ("1", "true", "yes", "on")


# ── Database (single source of truth) ─────────────────────────────────────────
DB_PATH = os.environ.get("DB_PATH", "/data/tasks.db")

# ── Internal API (web UI -> server CRUD) ──────────────────────────────────────
# Shared secret so the publicly-reachable /api/* endpoints only answer the web
# container (and anything else holding the key). The web container sends it as
# the X-Internal-Key header. If unset, the API refuses all calls (fail closed).
INTERNAL_API_KEY = os.environ.get("INTERNAL_API_KEY", "")
# Where the web container reaches the server (same compose network, by name).
TASKBOT_API_URL = os.environ.get("TASKBOT_API_URL", "http://taskbot:8080").rstrip("/")

# ── Task-bot SMS dormancy switch ──────────────────────────────────────────────
# Gates ONLY task-bot outbound SMS (daily digest + reply-to-complete confirms).
# The Bloom & Rose voice switchboard, call/voicemail alerts, Wave MFA capture,
# the customer auto-reply, and /sms/send + /sms/alert are NOT gated by this —
# they stay live independently.
SMS_ENABLED = _bool("SMS_ENABLED", default=False)

# ── Twilio (core) ─────────────────────────────────────────────────────────────
TWILIO_SID  = os.environ.get("TWILIO_SID", "")
TWILIO_AUTH = os.environ.get("TWILIO_AUTH", "")
TWILIO_FROM = os.environ.get("TWILIO_FROM", "")

# ── Twilio (API key — used for outbound calls) ────────────────────────────────
TWILIO_API_KEY    = os.environ.get("TWILIO_API_KEY", "")
TWILIO_API_SECRET = os.environ.get("TWILIO_API_SECRET", "")

# ── Bloom & Rose voice routing ────────────────────────────────────────────────
FORWARD_NUMBER = os.environ.get("FORWARD_NUMBER", "")
SMS_SECRET     = os.environ.get("SMS_SECRET", "")   # key for /sms/send and /sms/alert

# ── Users (TaskBot recipients) ────────────────────────────────────────────────
USERS = {
    "Josh": {"phone": os.environ.get("PHONE_JOSH", "")},
    "JB":   {"phone": os.environ.get("PHONE_JB", "")},
    "Zach": {"phone": os.environ.get("PHONE_ZACH", "")},
}

# Canonical lowercase owner keys used in the DB.
OWNERS = ("josh", "jb", "zach")

USERNAME_BY_OWNER = {name.lower(): name for name in USERS}   # "josh" -> "Josh"
PHONE_TO_USER = {v["phone"]: k for k, v in USERS.items() if v["phone"]}
ALERT_RECIPIENTS = [v["phone"] for v in USERS.values() if v["phone"]]


def owner_of(name: str) -> str:
    """Normalize a display name or owner key to a canonical owner, or '' if unknown."""
    key = (name or "").strip().lower()
    return key if key in OWNERS else ""


# ── Server ────────────────────────────────────────────────────────────────────
PORT     = int(os.environ.get("PORT", "8080"))
BASE_URL = os.environ.get("BASE_URL", "").rstrip("/")   # e.g. https://switchboard.thebloomandrose.com

# ── Wave MFA (writes captured code to file for Playwright to pick up) ─────────
MFA_CODE_FILE = os.environ.get("MFA_CODE_FILE", "/data/wave_mfa_code.txt")
