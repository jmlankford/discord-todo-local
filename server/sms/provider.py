"""
SMS provider adapter interface.

One seam so the day Bloom & Rose switches away from Twilio it's a single new
class, not a sweep through the codebase. Deliberately minimal — "send a message"
and "validate an inbound webhook" — which is all the task-bot and switchboard
need from a provider.
"""

from abc import ABC, abstractmethod


class SmsProvider(ABC):
    @abstractmethod
    def send(self, to: str, body: str) -> str:
        """Send ONE SMS. Returns a provider message id. Raises on failure."""
        raise NotImplementedError

    @abstractmethod
    def validate_webhook(self, url: str, params: dict, signature: str) -> bool:
        """Return True if an inbound webhook is authentically from the provider."""
        raise NotImplementedError
