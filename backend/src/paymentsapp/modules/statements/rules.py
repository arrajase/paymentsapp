"""Categories, merchant rules and detector settings from config/insights.yaml (plan M10, M11), checked on load."""

import re
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

from paymentsapp.core.config import load_yaml_config


@dataclass(frozen=True)
class Category:
    key: str
    label: str
    spend: bool


@dataclass(frozen=True)
class InsightsConfig:
    categories: dict[str, Category]
    rules: tuple[tuple[str, tuple[str, ...]], ...]  # (category, words), in order
    detectors: dict[str, dict[str, int]]
    cards: dict[str, int]
    refreshes_per_hour: int

    def label(self, category: str) -> str:
        return self.categories[category].label if category in self.categories else category

    def is_spend(self, category: str) -> bool:
        return category in self.categories and self.categories[category].spend

    @property
    def ai_categories(self) -> list[str]:
        """What the AI may answer for a merchant: spending categories only, never the money-movement ones."""
        return [c.key for c in self.categories.values() if c.spend and c.key != "transfers"]


def parse_insights_config(data: dict[str, Any]) -> InsightsConfig:
    categories = {
        key: Category(key=key, label=str(spec["label"]), spend=bool(spec["spend"]))
        for key, spec in (data.get("categories") or {}).items()
    }
    for required in ("other", "transfers", "wallet_topup", "own_transfer", "income"):
        if required not in categories:
            raise ValueError(f"insights.yaml: category {required} is required")
    rules = []
    for rule in data.get("rules") or []:
        if rule["category"] not in categories:
            raise ValueError(f"insights.yaml: rule for unknown category {rule['category']}")
        rules.append((str(rule["category"]), tuple(str(w).lower() for w in rule["words"])))
    detectors = {name: {k: int(v) for k, v in spec.items()} for name, spec in (data.get("detectors") or {}).items()}
    cards = {k: int(v) for k, v in (data.get("cards") or {}).items()}
    for key in ("max_per_run", "expires_after_days", "history_days"):
        if cards.get(key, 0) <= 0:
            raise ValueError(f"insights.yaml: cards.{key} must be a positive number")
    return InsightsConfig(categories, tuple(rules), detectors, cards, int(data.get("refreshes_per_hour", 3)))


@lru_cache
def get_insights_config() -> InsightsConfig:
    return parse_insights_config(load_yaml_config("insights"))


_WORDS = re.compile(r"[a-z0-9]+")


def merchant_handle(upi_id: str | None) -> str | None:
    """The merchant part of a UPI ID: 'swiggy.food@icici' -> 'swiggy.food'. None for a missing or numeric one
    (a mobile number used as a UPI ID identifies a person, not a merchant)."""
    if not upi_id or "@" not in upi_id:
        return None
    handle = upi_id.split("@", 1)[0].strip().lower()
    if not handle or handle.replace(".", "").isdigit():
        return None
    return handle


def rule_category(*texts: str | None) -> str | None:
    """The first rule whose word appears as a word, or the start of one, in any of the texts."""
    words = [w for text in texts if text for w in _WORDS.findall(text.lower())]
    for category, rule_words in get_insights_config().rules:
        for word in rule_words:
            if any(w == word or (len(word) >= 4 and w.startswith(word)) for w in words):
                return category
    return None
