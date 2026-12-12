"""Redaction before anything reaches an AI model (plan 7.5).

Removes what identifies a person: UPI IDs, email addresses, phone numbers, and runs of digits long enough to be an
account, card or reference number. What's left of a bank narration ("UPI paid to cafe") is enough to categorise a
merchant. find_identifiers is the same check run on what the model sends back.
"""

import re

_UPI_OR_EMAIL = re.compile(r"[\w.\-+]+@[\w.\-]+")
_PHONE = re.compile(r"(?:\+?91[\s\-]?)?[6-9]\d{4}[\s\-]?\d{5}\b")
_LONG_DIGITS = re.compile(r"\d[\d\s\-]{5,}\d")
_SPACES = re.compile(r"\s+")

MAX_TEXT = 80


def redact(text: str | None) -> str:
    """The text with identifiers replaced, shortened to MAX_TEXT characters. Empty for None."""
    if not text:
        return ""
    cleaned = _UPI_OR_EMAIL.sub("[id]", text)
    cleaned = _PHONE.sub("[phone]", cleaned)
    cleaned = _LONG_DIGITS.sub("[number]", cleaned)
    return _SPACES.sub(" ", cleaned).strip()[:MAX_TEXT]


def find_identifiers(text: str) -> list[str]:
    """Identifiers in a model's output; any at all means the output is not used."""
    return _UPI_OR_EMAIL.findall(text) + _PHONE.findall(text) + _LONG_DIGITS.findall(text)
