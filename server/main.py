"""
TaskBot v2 — Flask Application Entry Point

The SQLite DB is the single source of truth (Discord removed). This server is
the only DB writer and exposes an internal CRUD API that the web UI calls.

Endpoints:
  /api/*                        → task CRUD for the web UI (see tasks_api.py)
  POST /send                    → run the digest now (optional ?user=Josh)
  POST /trigger                 → random-delay then run the digest
  POST /reply                   → Twilio inbound SMS webhook (task completion)
  POST /sms                     → Twilio inbound SMS webhook (switchboard)
  POST /sms/send                → send a one-off SMS (switchboard, ungated)
  POST /sms/alert               → broadcast SMS to recipients (switchboard, ungated)
  POST /voice, /voice/bridge, /voice/voicemail, /voice/voicemail-handler → switchboard
  GET  /health                  → health check

Scheduling: APScheduler fires the digest at 6:30 PM ET daily, with a random
0–120 minute delay. With SMS_ENABLED=false the digest logs what it WOULD send.
"""

import logging
import random
import threading
from datetime import datetime, timedelta
from functools import wraps

import pytz
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from flask import Flask, request, jsonify

import config
import db
import digest
import reply
import voice
from sms import get_provider
from tasks_api import bp as tasks_api_bp

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
logging.getLogger("apscheduler").setLevel(logging.INFO)

app = Flask(__name__)
app.logger.setLevel(logging.INFO)
app.register_blueprint(tasks_api_bp)
ET = pytz.timezone("America/New_York")

# Make sure the schema exists before anything serves traffic.
db.init_db()


def _run_digest_safely(only_user=None):
    """Run the digest where an exception can't vanish from a detached thread."""
    try:
        digest.run_digest(only_user)
    except Exception as e:
        app.logger.exception("[digest] run_digest failed")
        try:
            from messaging import alert_josh
            alert_josh(f"⚠️ TaskBot: the daily digest had a problem ({type(e).__name__}: "
                       f"{str(e)[:200]}). Check the container logs.")
        except Exception:
            app.logger.exception("[digest] could not send crash alert")


# ── Twilio webhook signature validation (via the provider adapter) ────────────

def validate_twilio(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        signature = request.headers.get("X-Twilio-Signature", "")
        url    = f"{config.BASE_URL}{request.path}"
        params = request.form.to_dict()
        if not get_provider().validate_webhook(url, params, signature):
            app.logger.warning("[security] Invalid webhook signature on %s", request.path)
            return "Forbidden", 403
        return f(*args, **kwargs)
    return decorated


# ── Digest routes ─────────────────────────────────────────────────────────────

@app.route("/send", methods=["POST"])
def route_send():
    only_user = request.args.get("user")
    threading.Thread(target=_run_digest_safely, args=(only_user,), daemon=True).start()
    return jsonify({"status": "digest started", "user": only_user or "all"}), 200


@app.route("/trigger", methods=["POST"])
def route_trigger():
    delay = random.randint(0, 7200)
    eta = datetime.now(ET) + timedelta(seconds=delay)
    app.logger.info("[trigger] Running digest in %dm %ds (~%s)",
                    delay // 60, delay % 60, eta.strftime("%I:%M %p ET"))
    threading.Timer(delay, _run_digest_safely).start()
    return jsonify({"status": "scheduled", "delay_seconds": delay}), 200


@app.route("/reply", methods=["POST"])
@validate_twilio
def route_reply():
    from_number = request.form.get("From", "")
    body        = request.form.get("Body", "")
    threading.Thread(target=reply.handle_reply, args=(from_number, body), daemon=True).start()
    return ('<?xml version="1.0" encoding="UTF-8"?><Response></Response>', 200,
            {"Content-Type": "text/xml"})


# ── Switchboard SMS routes ────────────────────────────────────────────────────

@app.route("/sms", methods=["POST"])
@validate_twilio
def route_sms():
    twiml = voice.handle_inbound_sms(request.form, reply.handle_reply)
    return (twiml, 200, {"Content-Type": "text/xml"})


@app.route("/sms/send", methods=["POST"])
def route_sms_send():
    result, status = voice.handle_send_sms(request.form, request.args)
    return jsonify(result), status


@app.route("/sms/alert", methods=["POST"])
def route_sms_alert():
    result, status = voice.handle_send_alert(request.form, request.args)
    return jsonify(result), status


# ── Switchboard voice routes ──────────────────────────────────────────────────

@app.route("/voice", methods=["POST"])
@validate_twilio
def route_voice():
    return (voice.handle_inbound_call(request.form), 200, {"Content-Type": "text/xml"})


@app.route("/voice/bridge", methods=["POST"])
@app.route("/voice/bridge/<call_sid>", methods=["POST"])
@validate_twilio
def route_voice_bridge(call_sid=""):
    return (voice.handle_bridge(request.form, call_sid), 200, {"Content-Type": "text/xml"})


@app.route("/voice/voicemail", methods=["POST"])
@validate_twilio
def route_voicemail():
    return (voice.handle_voicemail(request.form), 200, {"Content-Type": "text/xml"})


@app.route("/voice/voicemail-handler", methods=["POST"])
@validate_twilio
def route_voicemail_handler():
    return (voice.handle_voicemail_handler(request.form), 200, {"Content-Type": "text/xml"})


# ── Health ────────────────────────────────────────────────────────────────────

@app.route("/health")
def health():
    return jsonify({
        "status": "ok",
        "sms_enabled": config.SMS_ENABLED,
        "time_et": datetime.now(ET).strftime("%Y-%m-%d %I:%M %p ET"),
    }), 200


# ── Scheduler ─────────────────────────────────────────────────────────────────

def _scheduled_trigger():
    delay = random.randint(0, 7200)
    eta = datetime.now(ET) + timedelta(seconds=delay)
    app.logger.info("[scheduler] Daily trigger fired. Digest in %dm %ds (~%s)",
                    delay // 60, delay % 60, eta.strftime("%I:%M %p ET"))
    threading.Timer(delay, _run_digest_safely).start()


def start_scheduler():
    scheduler = BackgroundScheduler(timezone=ET)
    scheduler.add_job(
        func=_scheduled_trigger,
        trigger=CronTrigger(hour=18, minute=30, timezone=ET),
        id="daily_task_send",
        replace_existing=True,
    )
    scheduler.start()
    app.logger.info("[scheduler] APScheduler started — daily digest at 6:30 PM ET "
                    "(SMS_ENABLED=%s).", config.SMS_ENABLED)
    return scheduler


if __name__ == "__main__":
    start_scheduler()
    app.run(host="0.0.0.0", port=config.PORT)
