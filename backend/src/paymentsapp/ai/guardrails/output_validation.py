"""Checking an AI-written card before anyone sees it (plan 7.5): every number in it must be one of the figures it
was given, it must not leak an identifier, must not make a banned claim, and must fit the card."""

import re

from paymentsapp.ai.guardrails.financial_claims import banned_claims
from paymentsapp.ai.guardrails.pii_redaction import find_identifiers

_NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")
MAX_TITLE = 60
MAX_BODY = 200


def _numbers(text: str) -> set[str]:
    return {n.replace(",", "").rstrip(".") for n in _NUMBER.findall(text)}


def problems(title: str, body: str, facts: dict[str, str]) -> list[str]:
    """Why the card can't be used; empty when it can."""
    found = []
    text = f"{title} {body}"
    if not title.strip() or not body.strip():
        found.append("empty")
    if len(title) > MAX_TITLE or len(body) > MAX_BODY:
        found.append("too long")
    allowed = set().union(*(_numbers(v) for v in facts.values())) if facts else set()
    invented = _numbers(text) - allowed
    if invented:
        found.append(f"numbers not in the facts: {', '.join(sorted(invented))}")
    if find_identifiers(text):
        found.append("contains an identifier")
    claims = banned_claims(text)
    if claims:
        found.append(f"banned wording: {', '.join(claims)}")
    return found
