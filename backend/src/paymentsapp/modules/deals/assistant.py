"""The deals assistant (plan M12): a chat that suggests something payable that fits the customer's budget and habits.

Each customer message:
1. is understood as a structured request (ai/agents/deals_recommender.py), with words from the catalogue only;
2. finds matching items from active merchants in the customer's chosen city (code);
3. ranks them for this customer (code): what fits the wallet balance and their usual spend, shops they've paid
   before, approved discounts, rating and being in their area. Nothing costing more than the wallet holds is
   offered, unless nothing else matches;
4. gets a short reply worded from those results and figures only, checked, or template text.

What was shown and why is kept on the chat message and written to the audit log (plan 8.7). The chat needs the
ai_deals feature switch, the personalised offers consent and a chosen location.
"""

import statistics
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from paymentsapp.ai.agents import deals_recommender as ai
from paymentsapp.core.crypto import get_cipher
from paymentsapp.core.errors import AppError
from paymentsapp.integrations.registry import get_llm
from paymentsapp.modules.audit.service import Actor, record
from paymentsapp.modules.compliance.limits import IST, rupees
from paymentsapp.modules.consent import service as consent
from paymentsapp.modules.controls.service import get_value
from paymentsapp.modules.deals.catalogue import current_discount, deals_config, locations
from paymentsapp.modules.deals.models import CustomerLocation, DealMessage, Merchant, MerchantItem
from paymentsapp.modules.payments.models import Payment
from paymentsapp.modules.statements.models import SpendTransaction
from paymentsapp.modules.wallet import ledger

OFFERS = consent.PERSONALISED_OFFERS
FOOD = ("dining", "food_delivery")
HISTORY_DAYS = 120
_WORDS = ai._WORD
_STOP = {"and", "with", "the", "for", "of"}  # name words that say nothing about the food


def _now() -> datetime:
    return datetime.now(UTC)


def _text_context(message_id: uuid.UUID) -> str:
    return f"deal_messages.text:{message_id}"


# ---- Prerequisites and location ----------------------------------------------------------------------------------


async def require_enabled(session: AsyncSession, customer_id: uuid.UUID) -> None:
    if not await get_value(session, "ai_deals"):
        raise AppError("FEATURE_OFF", "the deals assistant is paused; please try again later", status_code=503)
    if not await consent.is_granted(session, customer_id, OFFERS):
        raise AppError("CONSENT_REQUIRED", "turn on personalised offers first", status_code=403)


async def get_location(session: AsyncSession, customer_id: uuid.UUID) -> CustomerLocation | None:
    return await session.get(CustomerLocation, customer_id)


async def set_location(
    session: AsyncSession, customer_id: uuid.UUID, actor: Actor, city: str, area: str
) -> CustomerLocation:
    await require_enabled(session, customer_id)
    if area not in locations().get(city, []):
        raise AppError("UNKNOWN_LOCATION", "choose one of the listed cities and areas", status_code=422)
    row = await session.get(CustomerLocation, customer_id)
    if row is None:
        row = CustomerLocation(customer_id=customer_id, city=city, area=area, set_at=_now())
        session.add(row)
    row.city, row.area, row.set_at = city, area, _now()
    await session.flush()
    await record(session, actor, "deals.location_set", "customer", str(customer_id), after={"city": city, "area": area})
    await session.commit()
    return row


# ---- The customer's spending profile -----------------------------------------------------------------------------


@dataclass
class Profile:
    balance: int
    typical: int | None  # their usual shop payment (wallet) or food spend (bank), in paise
    over_usual: bool  # this month's food spend is already above their usual month
    paid_merchants: set[str] = field(default_factory=set)  # merchant UPI IDs they have paid


async def profile(session: AsyncSession, customer_id: uuid.UUID) -> Profile:
    since = _now() - timedelta(days=HISTORY_DAYS)
    payments = (
        await session.execute(
            select(Payment.amount, Payment.completed_at, Payment.counterparty_masked).where(
                Payment.customer_id == customer_id,
                Payment.kind == "merchant",
                Payment.status == "SUCCESS",
                Payment.completed_at >= since,
            )
        )
    ).all()
    food: list[tuple[int, datetime]] = [(amount, when) for amount, when, _ in payments if when is not None]
    # Bank lines held for insights (only with that consent) add food spending outside the wallet.
    bank = (
        await session.execute(
            select(SpendTransaction.amount, SpendTransaction.occurred_on).where(
                SpendTransaction.customer_id == customer_id,
                SpendTransaction.source == "bank",
                SpendTransaction.direction == "out",
                SpendTransaction.category.in_(FOOD),
                SpendTransaction.occurred_on >= since.astimezone(IST).date(),
            )
        )
    ).all()
    food += [(amount, datetime.combine(day, datetime.min.time(), tzinfo=IST)) for amount, day in bank]

    typical = int(statistics.median(a for a, _ in food)) if len(food) >= 2 else None
    this_month = datetime.now(IST).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    spent_now = sum(a for a, when in food if when >= this_month)
    earlier = [(a, when) for a, when in food if when < this_month]
    months = {(when.astimezone(IST).year, when.astimezone(IST).month) for _, when in earlier}
    usual_month = sum(a for a, _ in earlier) // len(months) if months else None
    return Profile(
        balance=await ledger.wallet_balance(session, customer_id),
        typical=typical,
        over_usual=bool(usual_month and spent_now > usual_month),
        paid_merchants={str(upi).lower() for _, _, upi in payments},
    )


# ---- Finding and ranking -----------------------------------------------------------------------------------------


@dataclass
class Option:
    item: MerchantItem
    merchant: Merchant
    price: int
    discount: int  # percent, 0 for none
    net: int
    score: float
    reasons: list[str]
    paid_before: bool
    affordable: bool

    def as_dict(self) -> dict[str, Any]:
        return {
            "item_id": str(self.item.id),
            "merchant_id": str(self.merchant.id),
            "item": self.item.name,
            "merchant": self.merchant.name,
            "upi_id": self.merchant.upi_id,
            "area": self.merchant.area,
            "rating": self.merchant.rating,
            "price": self.price,
            "discount_percent": self.discount,
            "net_price": self.net,
            "reasons": self.reasons,
            "paid_before": self.paid_before,
            "affordable": self.affordable,
        }


async def vocabulary(session: AsyncSession, city: str) -> set[str]:
    rows = (
        await session.execute(
            select(MerchantItem.tags, MerchantItem.name)
            .join(Merchant, Merchant.id == MerchantItem.merchant_id)
            .where(Merchant.city == city, Merchant.active, MerchantItem.active)
        )
    ).all()
    words: set[str] = set()
    for tags, name in rows:
        for text in [*tags, name]:
            words.update(w for w in _WORDS.findall(text.lower()) if len(w) >= 3 and w not in _STOP)
    return words


def _relevance(item: MerchantItem, keywords: list[str]) -> int:
    words = {w for text in [*item.tags, item.name] for w in _WORDS.findall(text.lower())}
    return sum(1 for k in keywords if k in words)


async def rank(
    session: AsyncSession, request: ai.Request, where: CustomerLocation, me: Profile, below: int | None
) -> tuple[list[Option], bool]:
    """The best options and whether every match costs more than the wallet holds."""
    rows = (
        await session.execute(
            select(MerchantItem, Merchant)
            .join(Merchant, Merchant.id == MerchantItem.merchant_id)
            .where(Merchant.city == where.city, Merchant.active, MerchantItem.active)
        )
    ).all()
    options: list[Option] = []
    discounts: dict[uuid.UUID, int] = {}
    for item, merchant in rows:
        relevance = _relevance(item, request.keywords)
        if relevance == 0 or (request.near_me_only and merchant.area != where.area):
            continue
        if merchant.id not in discounts:
            found = await current_discount(session, merchant.id)
            discounts[merchant.id] = found.percent if found else 0
        percent = discounts[merchant.id]
        net = item.price * (100 - percent) // 100
        if request.max_price is not None and net > request.max_price * 100:
            continue
        if below is not None and net >= below:
            continue
        paid_before = merchant.upi_id.lower() in me.paid_merchants
        score = 40.0 * relevance + (merchant.rating or 0) * 4 + percent * 0.5
        reasons = []
        if percent:
            reasons.append(f"{rupees(net)} after {percent}% off")
        if me.typical:
            ratio = net / me.typical
            if ratio <= 1.2:
                reasons.append(f"Within your usual {rupees(me.typical)}")
            elif ratio > 1.5:
                score -= min(30.0, 20 * (ratio - 1.5))
            if me.over_usual:
                score -= 10 * ratio  # already above their usual month: lean cheaper
        if paid_before:
            score += 15
            reasons.append("You've paid here before")
        if merchant.area == where.area:
            score += 10
            reasons.append(f"In {merchant.area}")
        if merchant.rating:
            reasons.append(f"Rated {merchant.rating:.1f}")
        options.append(Option(item, merchant, item.price, percent, net, score, reasons, paid_before, net <= me.balance))
    options.sort(key=lambda o: (-o.score, o.net))
    limit = int(deals_config()["chat"]["options_per_reply"])
    affordable = [o for o in options if o.affordable]
    if affordable:
        return affordable[:limit], False
    return options[:1], bool(options)  # nothing fits the wallet: show the best match, flagged


# ---- The chat ----------------------------------------------------------------------------------------------------


@dataclass
class Reply:
    message: DealMessage
    text: str
    options: list[dict[str, Any]]
    over_budget: bool
    needs_location: bool = False


def _template(
    request: ai.Request, options: list[Option], over_budget: bool, where: CustomerLocation, cheaper: bool = False
) -> str:
    if request.intent == "other":
        return (
            "I can help you find food and treats from shops in your area. "
            "Try “I'm craving cakes” or “dinner under ₹300”."
        )
    what = ", ".join(request.keywords) or "that"
    if not options and cheaper:
        return f"Those were already the lowest-priced {what} options I found in {where.city}."
    if not options:
        return f"I couldn't find {what} in {where.city} right now. Try another kind of food, or a higher price."
    if over_budget:
        return f"This is the closest match for {what}, but it costs more than your wallet holds. Add money to order it."
    if len(options) == 1:
        return f"Here is a good option for {what} in {where.city}."
    return f"Here are {len(options)} good options for {what} in {where.city}."


async def _recent(session: AsyncSession, customer_id: uuid.UUID, limit: int) -> list[DealMessage]:
    rows = await session.scalars(
        select(DealMessage)
        .where(DealMessage.customer_id == customer_id)
        .order_by(DealMessage.created_at.desc())
        .limit(limit)
    )
    return list(reversed(rows.all()))


def message_text(message: DealMessage) -> str:
    return get_cipher().decrypt(message.text_encrypted, _text_context(message.id))


def _new_message(customer_id: uuid.UUID, role: str, text: str, **fields: Any) -> DealMessage:
    message = DealMessage(id=uuid.uuid4(), customer_id=customer_id, role=role, text_encrypted="", **fields)
    message.text_encrypted = get_cipher().encrypt(text, _text_context(message.id))
    return message


async def chat(session: AsyncSession, customer_id: uuid.UUID, actor: Actor, text: str) -> Reply:
    await require_enabled(session, customer_id)
    cfg = deals_config()["chat"]
    recent_count = await session.scalar(
        select(func.count()).where(
            DealMessage.customer_id == customer_id,
            DealMessage.role == "customer",
            DealMessage.created_at > _now() - timedelta(hours=1),
        )
    )
    if (recent_count or 0) >= int(cfg["messages_per_hour"]):
        raise AppError(
            "RATE_LIMITED",
            "that's a lot of questions; try again in a little while",
            429,
            headers={"Retry-After": "600"},
        )
    where = await get_location(session, customer_id)
    if where is None:
        raise AppError("LOCATION_REQUIRED", "choose your city and area first", status_code=409)

    history = await _recent(session, customer_id, int(cfg["history_messages"]))
    previous_customer = next(
        (m for m in reversed(history) if m.role == "customer" and m.request and m.request.get("keywords")), None
    )
    previous_reply = next((m for m in reversed(history) if m.role == "assistant" and m.options), None)
    words = await vocabulary(session, where.city)
    llm = await get_llm(session)
    request, read_by = await ai.understand(llm, text, previous_customer.request if previous_customer else None, words)

    below = None
    if request.intent == "refine" and previous_customer is not None and previous_customer.request:
        prior = previous_customer.request
        request.keywords = request.keywords or list(prior.get("keywords") or [])
        if request.max_price is None and isinstance(prior.get("max_price"), int):
            request.max_price = prior["max_price"]
        if request.cheaper and previous_reply and previous_reply.options:
            below = min(int(o["net_price"]) for o in previous_reply.options)
        request.intent = "find"

    me = await profile(session, customer_id)
    options: list[Option] = []
    over_budget = False
    if request.intent == "find" and request.keywords:
        options, over_budget = await rank(session, request, where, me, below)

    template = _template(request, options, over_budget, where, below is not None)
    if request.intent == "other":
        reply_text, written_by = template, ai.TEMPLATE
    else:
        facts: dict[str, object] = {
            "asked_for": ", ".join(request.keywords),
            "city": where.city,
            "area": where.area,
            "wallet_balance": rupees(me.balance),
            "usual_spend": rupees(me.typical) if me.typical else None,
            "over_budget": over_budget,
            "options": [
                {
                    "item": o.item.name,
                    "shop": o.merchant.name,
                    "price": rupees(o.price),
                    "price_after_discount": rupees(o.net) if o.discount else None,
                    "discount": f"{o.discount}%" if o.discount else None,
                    "reasons": o.reasons,
                }
                for o in options
            ],
        }
        reply_text, written_by = await ai.word_reply(llm, facts, template)

    shown = [o.as_dict() for o in options]
    session.add(_new_message(customer_id, "customer", text[:500], request={**request.as_dict(), "read_by": read_by}))
    await session.flush()
    assistant = _new_message(
        customer_id,
        "assistant",
        reply_text,
        options=shown,
        written_by=written_by,
        prompt_version=ai.PROMPT_VERSION if written_by != ai.TEMPLATE or read_by != ai.TEMPLATE else None,
    )
    session.add(assistant)
    await session.flush()
    await record(
        session,
        actor,
        "deals.options_shown",
        "customer",
        str(customer_id),
        after={
            "request": request.as_dict(),
            "items": [o["item_id"] for o in shown],
            "reasons": [o["reasons"] for o in shown],
            "over_budget": over_budget,
            "read_by": read_by,
            "written_by": written_by,
        },
    )
    await session.commit()
    return Reply(assistant, reply_text, shown, over_budget)


async def history(session: AsyncSession, customer_id: uuid.UUID) -> list[DealMessage]:
    return await _recent(session, customer_id, 40)


async def clear(session: AsyncSession, customer_id: uuid.UUID, actor: Actor) -> None:
    await session.execute(delete(DealMessage).where(DealMessage.customer_id == customer_id))
    await record(session, actor, "deals.chat_cleared", "customer", str(customer_id))
    await session.commit()


async def purge(session: AsyncSession, customer_id: uuid.UUID, actor: Actor) -> None:
    """The personalised offers consent was withdrawn: delete the chat and the location. Joins the caller's
    transaction. The audit log keeps which items were shown, without the chat text."""
    await session.execute(delete(DealMessage).where(DealMessage.customer_id == customer_id))
    await session.execute(delete(CustomerLocation).where(CustomerLocation.customer_id == customer_id))
    await record(session, actor, "deals.purged", "customer", str(customer_id))


async def delete_old(session: AsyncSession) -> int:
    """Chat older than chat.keep_days. For the worker."""
    cutoff = _now() - timedelta(days=int(deals_config()["chat"]["keep_days"]))
    result = await session.execute(delete(DealMessage).where(DealMessage.created_at < cutoff))
    await session.commit()
    return int(result.rowcount or 0)  # type: ignore[attr-defined]
