"""
Twilio implementation of SmsProvider.

Also exposes place_call() for the voice switchboard's outbound (forwarded) leg.
That's Twilio-specific and not part of the SmsProvider contract — the switchboard
is a Twilio feature regardless of which SMS provider is in use — so it lives here
as an extra method rather than on the interface.
"""

import logging

from twilio.rest import Client
from twilio.request_validator import RequestValidator

import config
from sms.provider import SmsProvider

log = logging.getLogger("taskbot.sms.twilio")


class TwilioProvider(SmsProvider):
    def __init__(self):
        self._client = None
        self._validator = None

    def client(self) -> Client:
        if self._client is None:
            self._client = Client(config.TWILIO_SID, config.TWILIO_AUTH)
        return self._client

    def send(self, to: str, body: str) -> str:
        msg = self.client().messages.create(to=to, from_=config.TWILIO_FROM, body=body)
        return msg.sid

    def validate_webhook(self, url: str, params: dict, signature: str) -> bool:
        # No auth token configured -> cannot validate; treat as valid so a
        # misconfigured dev box isn't locked out (matches prior behaviour).
        if not config.TWILIO_AUTH:
            return True
        if self._validator is None:
            self._validator = RequestValidator(config.TWILIO_AUTH)
        return self._validator.validate(url, params, signature)

    # ── Twilio-specific extra (voice bridge) ──────────────────────────────────
    def place_call(self, to: str, url: str) -> str:
        call = self.client().calls.create(to=to, from_=config.TWILIO_FROM, url=url)
        return call.sid
