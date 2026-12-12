"""Wording an AI-written card must never use (plan 7.5, M12 guardrails, 8.7).

Spend insights describe the customer's own spending. They don't promise returns, recommend financial products or
give credit advice: that needs SEBI or RBI permissions the app doesn't have. A card that matches any of these is
replaced by its template.
"""

import re

_BANNED = [
    r"guarantee",
    r"risk[\s-]?free",
    r"assured",
    r"sure[\s-]?shot",
    r"\binvest",
    r"mutual fund",
    r"\bstocks?\b",
    r"\bshares?\b",
    r"\bcrypto",
    r"fixed deposit",
    r"\bfd\b",
    r"\bloan",
    r"credit card",
    r"interest rate",
    r"\breturns?\b",
    r"you should (buy|take|apply|switch)",
]
_PATTERN = re.compile("|".join(_BANNED), re.IGNORECASE)


def banned_claims(text: str) -> list[str]:
    return [m.group(0) for m in _PATTERN.finditer(text)]
