"""
Calendar-date helpers shared by the server and the web UI (the web image copies
this file in, like config.py). Dates are plain "YYYY-MM-DD" strings, which sort
correctly as text. No timezone logic here: callers pass "today" in.
"""

import re
from datetime import date

_ISO = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


def parse_date(value: str, field: str = "date") -> str:
    """Return a valid YYYY-MM-DD string, or raise ValueError."""
    value = str(value or "").strip()
    try:
        if not _ISO.fullmatch(value):
            raise ValueError
        return date.fromisoformat(value).isoformat()
    except ValueError:
        raise ValueError(f"{field} must be a valid date (YYYY-MM-DD)") from None


def short_date(value: str, today: str) -> str:
    """'2026-12-28' -> '12/28', or '1/5/27' when it isn't in the current year."""
    if not value:
        return ""
    year, month, day = value.split("-")
    text = f"{int(month)}/{int(day)}"
    return text if year == today[:4] else f"{text}/{year[2:]}"


def is_overdue(due: str, today: str) -> bool:
    """Due today is not overdue yet."""
    return bool(due) and due < today
