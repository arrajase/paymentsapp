"""Spend insights without a database (plan M10, M11): merchant rules, redaction, the checks on AI-written cards,
the detectors, and falling back to templates."""

from datetime import date, timedelta
from typing import Any

import pytest

from paymentsapp.ai.agents import spend_insights_agent as agent
from paymentsapp.ai.guardrails.output_validation import problems
from paymentsapp.ai.guardrails.pii_redaction import find_identifiers, redact
from paymentsapp.integrations.llm.base import LLMError
from paymentsapp.modules.insights.analysis import Finding, Tx, find, summarise
from paymentsapp.modules.statements.rules import get_insights_config, merchant_handle, rule_category

TODAY = date(2026, 11, 20)
CFG = get_insights_config()


# ---- Rules and redaction ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("handle", "narration", "category"),
    [
        ("swiggy.food", None, "food_delivery"),
        ("bigbasket", None, "groceries"),
        ("cornercafe", None, None),  # "cafe" is inside a word, not at its start
        ("blue.cafe", None, "dining"),
        (None, "UPI paid to NETFLIX monthly", "subscriptions"),
        ("someperson", "Fund Transfer To", None),
    ],
)
def test_merchant_rules(handle: str | None, narration: str | None, category: str | None) -> None:
    assert rule_category(handle, narration) == category


def test_merchant_handle_ignores_numeric_ids() -> None:
    assert merchant_handle("Swiggy.Food@icici") == "swiggy.food"
    assert merchant_handle("9876543210@ybl") is None
    assert merchant_handle(None) is None


def test_redaction_removes_identifiers() -> None:
    text = redact("Paid ravi.k@okaxis ph 98765 43210 acct 123456789012 via asha@example.com")
    assert "@" not in text and "98765" not in text and "123456789012" not in text
    assert find_identifiers("Call 9876543210") and not find_identifiers("Food up 32% this month")


# ---- Checks on AI-written cards ----------------------------------------------------------------------------------

FACTS = {"Category": "Food delivery", "This month so far": "₹4,200", "Same days last month": "₹3,180", "Change": "32%"}


def test_a_faithful_card_passes() -> None:
    assert problems("Food delivery up 32%", "You've spent ₹4,200 this month, against ₹3,180.", FACTS) == []


@pytest.mark.parametrize(
    ("body", "problem"),
    [
        ("You've spent ₹4,500 this month.", "numbers not in the facts"),
        ("Invest the rest in a mutual fund for guaranteed returns.", "banned wording"),
        ("Pay ravi@okaxis back, you spent ₹4,200.", "contains an identifier"),
        ("x" * 300, "too long"),
    ],
)
def test_unfaithful_cards_fail(body: str, problem: str) -> None:
    assert any(p.startswith(problem) for p in problems("Food delivery up 32%", body, FACTS))


# ---- Detectors -------------------------------------------------------------------------------------------------


def spend(day: date, rupees: int, category: str, merchant: str | None = None) -> Tx:
    return Tx(day, rupees * 100, "out", category, merchant)


def test_a_category_spike_against_the_same_days_last_month() -> None:
    txs = [spend(date(2026, 10, 5), 3180, "food_delivery"), spend(date(2026, 11, 5), 4200, "food_delivery")]
    [spike] = [f for f in find(txs, TODAY, 0, None, CFG) if f.detector == "category_spike"]
    assert spike.facts["Change"] == "32%" and spike.facts["This month so far"] == "₹4,200"
    assert spike.title == "Food delivery up 32%"


def test_spending_later_last_month_is_not_counted_against_this_month() -> None:
    # Last month's spend fell after the 20th, so by the same day it was zero: no comparison to make.
    txs = [spend(date(2026, 10, 25), 3180, "food_delivery"), spend(date(2026, 11, 5), 4200, "food_delivery")]
    assert not [f for f in find(txs, TODAY, 0, None, CFG) if f.detector == "category_spike"]


def test_recurring_and_duplicate_subscriptions() -> None:
    txs = []
    for months_ago in range(3):
        day = TODAY - timedelta(days=30 * months_ago + 2)
        txs += [spend(day, 199, "subscriptions", "music1"), spend(day, 149, "subscriptions", "music2")]
    findings = {f.detector: f for f in find(txs, TODAY, 0, None, CFG)}
    assert findings["recurring"].facts == {"Repeat payments": "2", "Each month": "₹348", "Each year": "₹4,176"}
    assert findings["duplicate_subscriptions"].facts["Each year"] == "₹4,176"


def test_a_large_one_off_payment() -> None:
    txs = [spend(TODAY - timedelta(days=20 + i), 300, "groceries") for i in range(6)]
    txs.append(spend(TODAY - timedelta(days=1), 5000, "shopping"))
    [big] = [f for f in find(txs, TODAY, 0, None, CFG) if f.detector == "large_one_off"]
    assert big.facts["Amount"] == "₹5,000" and big.facts["Your usual payment"] == "₹300"


def test_idle_wallet_money() -> None:
    [idle] = [f for f in find([], TODAY, 250000, TODAY - timedelta(days=40), CFG) if f.detector == "idle_balance"]
    assert idle.facts == {"Wallet balance": "₹2,500", "Days since last payment": "40"}


def test_money_moved_between_own_accounts_is_not_spending() -> None:
    txs = [
        Tx(date(2026, 11, 3), 50000, "in", "wallet_topup", None),
        Tx(date(2026, 11, 4), 20000, "out", "own_transfer", None),
        spend(date(2026, 11, 6), 100, "groceries"),
    ]
    summary = summarise(txs, TODAY, CFG)
    assert summary.spend_this_month == 10000 and summary.by_category == [("groceries", 10000)]


# ---- Writing cards ---------------------------------------------------------------------------------------------


class FakeModel:
    model = "fake-1"

    def __init__(self, answer: dict[str, Any] | Exception):
        self.answer = answer
        self.calls: list[str] = []

    async def complete_json(self, *, system: str, user: str, schema: dict[str, Any], name: str) -> dict[str, Any]:
        self.calls.append(user)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer

    async def check(self) -> None:
        return None


FINDING = Finding("category_spike", "category_spike:food_delivery", 1, FACTS, "Food delivery up 32%", "Template body")


async def test_cards_are_written_by_the_model_when_they_pass() -> None:
    model = FakeModel({"cards": [{"id": "c0", "title": "Food delivery up 32%", "body": "₹4,200 vs ₹3,180."}]})
    [card], note = await agent.write(model, [FINDING])
    assert card.written_by == "ai:fake-1" and card.body == "₹4,200 vs ₹3,180." and note is None
    assert "Food delivery" in model.calls[0] and "@" not in model.calls[0]


async def test_a_card_that_fails_its_checks_uses_the_template() -> None:
    model = FakeModel({"cards": [{"id": "c0", "title": "Food up", "body": "You spent ₹9,999!"}]})
    [card], note = await agent.write(model, [FINDING])
    assert card.written_by == "template" and card.body == "Template body" and note


async def test_no_model_or_a_failing_one_means_templates() -> None:
    [card], note = await agent.write(None, [FINDING])
    assert card.written_by == "template" and note == "no AI model enabled"
    [card], note = await agent.write(FakeModel(LLMError("timeout")), [FINDING])
    assert card.written_by == "template" and note and "unavailable" in note
