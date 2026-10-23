"""
SMS provider selection. Twilio is the only implementation today; swapping
providers means adding one class and changing the factory below.
"""

from sms.provider import SmsProvider
from sms.twilio_provider import TwilioProvider

_provider = None


def get_provider() -> SmsProvider:
    global _provider
    if _provider is None:
        _provider = TwilioProvider()
    return _provider
