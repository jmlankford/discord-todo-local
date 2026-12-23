"""
TaskBot v2 — Bloom & Rose voice & SMS switchboard handlers.

This is the business phone system, NOT the task bot: inbound-call conference
bridge + forward, voicemail, call/voicemail alerts, Wave MFA capture, the
customer auto-reply, and the /sms/send + /sms/alert endpoints. None of it is
gated by SMS_ENABLED — it stays live independently of task-bot dormancy.

All outbound SMS here goes through messaging.send_ops_sms / the SMS provider
adapter; outbound calls go through the provider's place_call (Twilio-specific).
"""

import os
import re
import time
import threading

from twilio.twiml.voice_response import VoiceResponse, Dial
from twilio.twiml.messaging_response import MessagingResponse

import config
import messaging
from reply import NUMBERS_ONLY
from sms import get_provider

WAVE_MFA_PATTERN = re.compile(
    r"(?:Wave|verification|code|confirm)[:\s]+(\d{6})", re.IGNORECASE
)


def _room_for(call_sid: str) -> str:
    """One conference per inbound call, so simultaneous callers never share a room."""
    safe = re.sub(r"[^A-Za-z0-9]", "", call_sid or "")
    return f"BloomAndRoseBridge-{safe}" if safe else "BloomAndRoseBridge"


# ── Inbound call handler (/voice) ─────────────────────────────────────────────

def handle_inbound_call(form: dict) -> str:
    """
    Inbound call to the Bloom & Rose number:
      1. Text ALERT_RECIPIENTS the caller info.
      2. Dial FORWARD_NUMBER into a conference room unique to this call.
      3. Put the inbound caller into the same conference.
    """
    from_number = form.get("From", "Unknown")
    from_city   = form.get("FromCity", "")
    from_state  = form.get("FromState", "")

    location = ""
    if from_city and from_state:
        location = f" ({from_city}, {from_state})"
    elif from_state:
        location = f" ({from_state})"

    alert_body = f"📞 Incoming call to Bloom & Rose from {from_number}{location}"

    def _send_alerts():
        for recipient in config.ALERT_RECIPIENTS:
            try:
                messaging.send_ops_sms(recipient, alert_body)
            except Exception as e:
                print(f"  [warn] Alert to {recipient} failed: {e}")

    threading.Thread(target=_send_alerts, daemon=True).start()

    # The call id travels in the path, not a query string: webhook signature
    # validation rebuilds the URL from the path alone.
    call_sid = re.sub(r"[^A-Za-z0-9]", "", form.get("CallSid", ""))
    bridge_url = f"{config.BASE_URL}/voice/bridge" + (f"/{call_sid}" if call_sid else "")

    def _dial_forward():
        try:
            get_provider().place_call(config.FORWARD_NUMBER, bridge_url)
        except Exception as e:
            print(f"  [warn] Could not dial forward number: {e}")

    threading.Thread(target=_dial_forward, daemon=True).start()

    resp = VoiceResponse()
    resp.say("Connecting your call to Bloom and Rose.", voice="alice")
    dial = Dial()
    dial.conference(
        _room_for(call_sid),
        start_conference_on_enter=True,
        end_conference_on_exit=True,
        wait_url="https://twimlets.com/holdmusic?Bucket=com.twilio.music.classical",
    )
    resp.append(dial)
    return str(resp)


# ── Conference bridge TwiML (/voice/bridge/<call_sid>) ────────────────────────

def handle_bridge(form: dict, call_sid: str = "") -> str:
    resp = VoiceResponse()
    dial = Dial()
    dial.conference(
        _room_for(call_sid),
        start_conference_on_enter=True,
        end_conference_on_exit=True,
    )
    resp.append(dial)
    return str(resp)


# ── Voicemail prompt (/voice/voicemail) ───────────────────────────────────────

def handle_voicemail(form: dict) -> str:
    handler_url = f"{config.BASE_URL}/voice/voicemail-handler"
    resp = VoiceResponse()
    resp.say("Please leave a message after the tone.", voice="alice")
    resp.record(max_length=120, action=handler_url, transcribe=False, play_beep=True)
    return str(resp)


# ── Voicemail recording handler (/voice/voicemail-handler) ────────────────────

def handle_voicemail_handler(form: dict) -> str:
    recording_url = form.get("RecordingUrl", "")
    from_number   = form.get("From", "Unknown")
    duration      = form.get("RecordingDuration", "?")

    if not recording_url:
        return handle_voicemail(form)

    alert_body = f"📬 New voicemail from {from_number} ({duration}s)\n{recording_url}.mp3"
    for recipient in config.ALERT_RECIPIENTS:
        try:
            messaging.send_ops_sms(recipient, alert_body)
        except Exception as e:
            print(f"  [warn] Voicemail alert to {recipient} failed: {e}")

    resp = VoiceResponse()
    resp.say("Your message has been recorded. Goodbye!", voice="alice")
    resp.hangup()
    return str(resp)


# ── Inbound SMS handler (/sms) ────────────────────────────────────────────────

def handle_inbound_sms(form: dict, task_reply_fn) -> str:
    """
    Every inbound SMS to the Bloom & Rose number:
      - Wave MFA codes  -> captured to file for Playwright
      - TaskBot numbers -> handed to task_reply_fn (reply.handle_reply)
      - everything else -> default deli reply
    """
    from_number = form.get("From", "")
    body        = form.get("Body", "").strip()

    match = WAVE_MFA_PATTERN.search(body)
    if match:
        mfa_code = match.group(1)
        try:
            os.makedirs(os.path.dirname(config.MFA_CODE_FILE), exist_ok=True)
            with open(config.MFA_CODE_FILE, "w") as f:
                f.write(mfa_code)
            print(f"[sms] Wave MFA code captured: {mfa_code}")
        except Exception as e:
            print(f"[sms] Could not write MFA code: {e}")
        resp = MessagingResponse()
        resp.message(f"Wave MFA code captured: {mfa_code}")
        return str(resp)

    is_task_user  = from_number in config.PHONE_TO_USER
    is_task_reply = bool(NUMBERS_ONLY.fullmatch(body))

    if is_task_user and is_task_reply:
        # reply.handle_reply handles its own (gated) outbound confirmation.
        threading.Thread(target=task_reply_fn, args=(from_number, body), daemon=True).start()
        return '<?xml version="1.0" encoding="UTF-8"?><Response></Response>'

    resp = MessagingResponse()
    resp.message("Thanks for texting Bloom & Rose Deli! We'll get back to you soon.")
    return str(resp)


# ── /sms/send — one-off SMS endpoint (switchboard, ungated) ───────────────────

def handle_send_sms(form: dict, args: dict):
    provided_key = args.get("key", "")
    if config.SMS_SECRET and provided_key != config.SMS_SECRET:
        return {"error": "Unauthorized"}, 401

    to   = form.get("to", "").strip()
    body = form.get("body", "").strip()
    if not to or not body:
        return {"error": "Missing 'to' or 'body'"}, 400

    try:
        sid = get_provider().send(to, body)
        return {"sid": sid, "status": "sent"}, 200
    except Exception as e:
        return {"error": str(e)}, 500


# ── /sms/alert — broadcast to all alert recipients (switchboard, ungated) ─────

def handle_send_alert(form: dict, args: dict):
    provided_key = args.get("key", "")
    if config.SMS_SECRET and provided_key != config.SMS_SECRET:
        return {"error": "Unauthorized"}, 401

    body = form.get("body", "").strip()
    if not body:
        return {"error": "Missing 'body'"}, 400

    provider = get_provider()
    results, errors = [], []
    for recipient in config.ALERT_RECIPIENTS:
        try:
            sid = provider.send(recipient, body)
            results.append({"to": recipient, "sid": sid})
            time.sleep(1)  # gentle rate limit between sends
        except Exception as e:
            errors.append({"to": recipient, "error": str(e)})

    return {"sent": results, "errors": errors}, (200 if not errors else 207)
