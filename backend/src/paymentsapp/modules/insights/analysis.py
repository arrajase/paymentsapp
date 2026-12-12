"""The numbers behind spend insights (plan M11): computed here, in code, never by the AI model.

Each detector looks at one customer's transactions and either finds nothing or proposes a Finding: its facts
(already formatted, so the model can only copy them), a template sentence, and an importance score in paise. What
makes one customer's cards different from another's is their own data, run through the same detectors.
"""

import calendar
import hashlib
import json
import statistics
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta

from paymentsapp.modules.compliance.limits import rupees
from paymentsapp.modules.statements.rules import InsightsConfig

SUBSCRIPTION_LIKE = {"subscriptions", "entertainment", "mobile_internet"}


@dataclass(frozen=True)
class Tx:
    day: date
    amount: int
    direction: str
    category: str
    merchant_key: str | None


@dataclass
class Finding:
    detector: str
    subject: str  # what it is about, e.g. "category_spike:food_delivery"; one current card per subject
    score: int
    facts: dict[str, str]  # label -> formatted value: what the model may say, and "How was this calculated?"
    title: str  # template wording, used when the model isn't, or its wording fails a check
    body: str

    @property
    def fingerprint(self) -> str:
        """Changes when the numbers change, so a stale card is replaced rather than kept."""
        return hashlib.sha256(json.dumps([self.subject, self.facts], sort_keys=True).encode()).hexdigest()


@dataclass
class Summary:
    month: str
    spend_this_month: int
    spend_same_days_last_month: int
    by_category: list[tuple[str, int]] = field(default_factory=list)  # (category, paise), largest first


def _pct(part: int, whole: int) -> int:
    return round(part * 100 / whole) if whole else 0


def _month_start(day: date) -> date:
    return day.replace(day=1)


def _previous_month_window(today: date) -> tuple[date, date, date]:
    """(first day, same day-of-month, last day) of the previous month."""
    first_this = _month_start(today)
    last_prev = first_this - timedelta(days=1)
    first_prev = last_prev.replace(day=1)
    same_day = first_prev.replace(day=min(today.day, last_prev.day))
    return first_prev, same_day, last_prev


def _spend(txs: list[Tx], cfg: InsightsConfig) -> list[Tx]:
    return [t for t in txs if t.direction == "out" and cfg.is_spend(t.category)]


def _by_category(txs: list[Tx], start: date, end: date) -> dict[str, int]:
    totals: dict[str, int] = defaultdict(int)
    for t in txs:
        if start <= t.day <= end:
            totals[t.category] += t.amount
    return totals


def summarise(txs: list[Tx], today: date, cfg: InsightsConfig) -> Summary:
    spend = _spend(txs, cfg)
    this = _by_category(spend, _month_start(today), today)
    first_prev, same_day, _ = _previous_month_window(today)
    last = _by_category(spend, first_prev, same_day)
    return Summary(
        month=today.strftime("%B %Y"),
        spend_this_month=sum(this.values()),
        spend_same_days_last_month=sum(last.values()),
        by_category=sorted(this.items(), key=lambda kv: -kv[1]),
    )


# ---- Detectors -------------------------------------------------------------------------------------------------


def _category_changes(spend: list[Tx], today: date, cfg: InsightsConfig) -> list[Finding]:
    this = _by_category(spend, _month_start(today), today)
    first_prev, same_day, _ = _previous_month_window(today)
    last = _by_category(spend, first_prev, same_day)
    up, down = cfg.detectors.get("category_spike", {}), cfg.detectors.get("category_drop", {})
    findings = []
    for category in set(this) | set(last):
        now, before = this.get(category, 0), last.get(category, 0)
        label = cfg.label(category)
        if before <= 0:
            continue
        change = now - before
        pct = _pct(abs(change), before)
        facts = {
            "Category": label,
            "This month so far": rupees(now),
            "Same days last month": rupees(before),
            "Change": f"{pct}%",
        }
        if change >= up.get("min_increase", 50000) and pct >= up.get("min_percent", 25):
            findings.append(
                Finding(
                    "category_spike",
                    f"category_spike:{category}",
                    change,
                    facts,
                    f"{label} up {pct}%",
                    f"You've spent {rupees(now)} on {label.lower()} this month, against {rupees(before)} by the same "
                    "day last month.",
                )
            )
        elif -change >= down.get("min_decrease", 50000) and pct >= down.get("min_percent", 25):
            findings.append(
                Finding(
                    "category_drop",
                    f"category_drop:{category}",
                    -change * 4 // 5,
                    facts,
                    f"{label} down {pct}%",
                    f"You've spent {rupees(now)} on {label.lower()} this month, against {rupees(before)} by the same "
                    "day last month.",
                )
            )
    return findings


def _recurring(spend: list[Tx], today: date, cfg: InsightsConfig) -> list[Finding]:
    rule = cfg.detectors.get("recurring", {})
    tolerance = rule.get("amount_tolerance_percent", 10) / 100
    window = today - timedelta(days=100)
    groups: dict[str, list[Tx]] = defaultdict(list)
    for t in spend:
        if t.merchant_key and t.day >= window:
            groups[t.merchant_key].append(t)
    repeats: list[Tx] = []  # the latest payment of each repeating merchant
    for payments in groups.values():
        if len(payments) < rule.get("min_payments", 2):
            continue
        payments.sort(key=lambda t: t.day)
        typical = statistics.median(p.amount for p in payments)
        gaps = [(b.day - a.day).days for a, b in zip(payments, payments[1:], strict=False)]
        if all(abs(p.amount - typical) <= typical * tolerance for p in payments) and all(
            rule.get("min_days_apart", 25) <= g <= rule.get("max_days_apart", 35) for g in gaps
        ):
            repeats.append(payments[-1])
    if not repeats:
        return []
    monthly = sum(t.amount for t in repeats)
    findings = [
        Finding(
            "recurring",
            "recurring",
            monthly * 12 // 10,
            {"Repeat payments": str(len(repeats)), "Each month": rupees(monthly), "Each year": rupees(monthly * 12)},
            f"{rupees(monthly)} a month in repeat payments",
            f"{len(repeats)} of your payments repeat about every month, adding up to {rupees(monthly * 12)} a year.",
        )
    ]
    by_category: dict[str, list[Tx]] = defaultdict(list)
    for t in repeats:
        if t.category in SUBSCRIPTION_LIKE:
            by_category[t.category].append(t)
    for category, items in by_category.items():
        if len(items) >= 2:
            yearly = sum(t.amount for t in items) * 12
            label = cfg.label(category)
            findings.append(
                Finding(
                    "duplicate_subscriptions",
                    f"duplicate_subscriptions:{category}",
                    yearly,
                    {"Category": label, "Repeat payments": str(len(items)), "Each year": rupees(yearly)},
                    f"{len(items)} repeat payments for {label.lower()}",
                    f"You pay {len(items)} services in {label.lower()} every month: {rupees(yearly)} a year. "
                    "Worth checking you use them all.",
                )
            )
    return findings


def _large_one_off(spend: list[Tx], today: date, cfg: InsightsConfig) -> list[Finding]:
    rule = cfg.detectors.get("large_one_off", {})
    recent_from = today - timedelta(days=rule.get("within_days", 7))
    history = [t.amount for t in spend if t.day < recent_from]
    if len(history) < rule.get("min_history", 5):
        return []
    typical = int(statistics.median(history))
    findings = []
    for t in spend:
        if t.day < recent_from or t.amount < rule.get("min_amount", 100000):
            continue
        if typical and t.amount >= typical * rule.get("multiple_of_typical", 3):
            label = cfg.label(t.category)
            when = t.day.strftime("%d %b")
            findings.append(
                Finding(
                    "large_one_off",
                    f"large_one_off:{t.day.isoformat()}:{t.amount}",
                    t.amount - typical,
                    {
                        "Date": when,
                        "Amount": rupees(t.amount),
                        "Category": label,
                        "Your usual payment": rupees(typical),
                    },
                    "A bigger payment than usual",
                    f"On {when} you paid {rupees(t.amount)} for {label.lower()}. Your usual payment is "
                    f"{rupees(typical)}.",
                )
            )
    return findings


def _month_projection(spend: list[Tx], today: date, cfg: InsightsConfig) -> list[Finding]:
    rule = cfg.detectors.get("month_projection", {})
    if today.day < rule.get("from_day", 7):
        return []
    first_prev, _, last_prev = _previous_month_window(today)
    last_total = sum(_by_category(spend, first_prev, last_prev).values())
    so_far = sum(_by_category(spend, _month_start(today), today).values())
    if last_total <= 0 or so_far <= 0:
        return []
    days = calendar.monthrange(today.year, today.month)[1]
    projected = so_far * days // today.day
    pct = _pct(abs(projected - last_total), last_total)
    if pct < rule.get("min_difference_percent", 10):
        return []
    direction = "more" if projected > last_total else "less"
    facts = {
        "Spent so far": rupees(so_far),
        "Heading for": rupees(projected),
        "Last month": rupees(last_total),
        "Difference": f"{pct}%",
    }
    return [
        Finding(
            "month_projection",
            "month_projection",
            abs(projected - last_total) // 2,
            facts,
            f"Heading for {pct}% {direction} than last month",
            f"At this pace you'll spend about {rupees(projected)} this month, against {rupees(last_total)} last month.",
        )
    ]


def _idle_balance(wallet_balance: int, last_spent: date | None, today: date, cfg: InsightsConfig) -> list[Finding]:
    rule = cfg.detectors.get("idle_balance", {})
    if wallet_balance < rule.get("min_balance", 100000) or last_spent is None:
        return []
    idle = (today - last_spent).days
    if idle < rule.get("idle_days", 30):
        return []
    return [
        Finding(
            "idle_balance",
            "idle_balance",
            wallet_balance // 4,
            {"Wallet balance": rupees(wallet_balance), "Days since last payment": str(idle)},
            f"{rupees(wallet_balance)} unused in your wallet",
            f"Your wallet has held {rupees(wallet_balance)} for {idle} days without a payment.",
        )
    ]


def _top_category(spend: list[Tx], today: date, cfg: InsightsConfig) -> list[Finding]:
    this = _by_category(spend, _month_start(today), today)
    total = sum(this.values())
    if not total:
        return []
    category, amount = max(this.items(), key=lambda kv: kv[1])
    share = _pct(amount, total)
    label = cfg.label(category)
    return [
        Finding(
            "top_category",
            f"top_category:{category}",
            1,  # shown when nothing more interesting is found
            {
                "Category": label,
                "Spent": rupees(amount),
                "All spending this month": rupees(total),
                "Share": f"{share}%",
            },
            f"Most of your spending: {label.lower()}",
            f"{label} is {share}% of your spending this month: {rupees(amount)} of {rupees(total)}.",
        )
    ]


def find(
    txs: list[Tx], today: date, wallet_balance: int, last_spent: date | None, cfg: InsightsConfig
) -> list[Finding]:
    """Every finding for one customer, most important first."""
    spend = _spend(txs, cfg)
    findings = (
        _category_changes(spend, today, cfg)
        + _recurring(spend, today, cfg)
        + _large_one_off(spend, today, cfg)
        + _month_projection(spend, today, cfg)
        + _idle_balance(wallet_balance, last_spent, today, cfg)
        + _top_category(spend, today, cfg)
    )
    return sorted(findings, key=lambda f: -f.score)
