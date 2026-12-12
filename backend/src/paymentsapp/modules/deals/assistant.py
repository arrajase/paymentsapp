"""The deals assistant (plan M12): a chat that suggests something payable that fits the customer's budget and habits.

Each customer message:
1. is understood as a structured request (ai/agents/deals_recommender.py), with words from the catalogue only;
2. finds matching items from active merchants in the customer's chosen city (code);
3. ranks them for this customer (code): what fits the wallet balance and their usual spend, shops they've paid
   before, approved discounts, rating and being in their area. Nothing costing more than the wallet holds is
   offered, unless nothing else matches. A place the customer already pays often, even one outside the catalogue,
   can be suggested too ("your usual place");
4. gets a short reply worded from those results and figures only, checked, or template text. If the customer has
   already spent more than in a usual month, the reply says so plainly: not buying is a fine answer too.

Neutral by design: merchants can't pay to be shown. The only thing a merchant controls is an approved discount, and
its effect on the ranking is capped (ranking weights in config/deals.yaml).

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

from paymentsapp.ai.agents import deals_agent as agent
from paymentsapp.ai.agents import deals_recommender as ai
from paymentsapp.ai.guardrails.pii_redaction import redact
from paymentsapp.core.crypto import get_cipher
from paymentsapp.core.errors import AppError
from paymentsapp.integrations.llm.base import LLMProvider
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
    spent_this_month: int
    usual_month: int | None  # an average earlier month, None without history
    paid_merchants: set[str] = field(default_factory=set)  # merchant UPI IDs they have paid
    places: dict[str, list[int]] = field(default_factory=dict)  # UPI ID -> amounts paid there (wallet)
    food_places: set[str] = field(default_factory=set)  # UPI IDs that spend insights put under food

    @property
    def over_usual(self) -> bool:
        return bool(self.usual_month and self.spent_this_month > self.usual_month)


async def profile(session: AsyncSession, customer_id: uuid.UUID) -> Profile:
    since = _now() - timedelta(days=HISTORY_DAYS)
    payments = (
        await session.execute(
            select(Payment.id, Payment.amount, Payment.completed_at, Payment.counterparty_masked).where(
                Payment.customer_id == customer_id,
                Payment.kind == "merchant",
                Payment.status == "SUCCESS",
                Payment.completed_at >= since,
            )
        )
    ).all()
    food: list[tuple[int, datetime]] = [(amount, when) for _, amount, when, _ in payments if when is not None]
    places: dict[str, list[int]] = {}
    for _, amount, _, upi in payments:
        places.setdefault(str(upi).lower(), []).append(amount)
    # Wallet payments that spend insights categorised (only with that consent) say which places are for food.
    food_ids = set(
        (
            await session.scalars(
                select(SpendTransaction.source_ref).where(
                    SpendTransaction.customer_id == customer_id,
                    SpendTransaction.source == "wallet",
                    SpendTransaction.category.in_(FOOD),
                )
            )
        ).all()
    )
    food_places = {str(upi).lower() for pid, _, _, upi in payments if str(pid) in food_ids}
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
        spent_this_month=spent_now,
        usual_month=usual_month,
        paid_merchants=set(places),
        places=places,
        food_places=food_places,
    )


# ---- Finding and ranking -----------------------------------------------------------------------------------------


@dataclass
class Option:
    kind: str  # "catalogue", or "usual": a place the customer pays often, outside the catalogue
    item_id: str | None
    item: str
    merchant: str
    upi_id: str
    area: str | None
    rating: float | None
    price: int
    discount: int  # percent, 0 for none
    net: int
    score: float
    reasons: list[str]
    paid_before: bool
    affordable: bool
    tags: list[str] = field(default_factory=list)  # for the agent: eggless, chocolate...

    def as_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "item_id": self.item_id,
            "item": self.item,
            "merchant": self.merchant,
            "upi_id": self.upi_id,
            "area": self.area,
            "rating": self.rating,
            "price": self.price,
            "discount_percent": self.discount,
            "net_price": self.net,
            "reasons": self.reasons,
            "paid_before": self.paid_before,
            "affordable": self.affordable,
        }


def _weights() -> dict[str, float]:
    return {k: float(v) for k, v in deals_config()["ranking"].items()}


USUAL_ITEM = "Your usual order"


def usual_place(
    me: Profile, keywords: list[str], skip: set[str], max_price: int | None, below: int | None
) -> Option | None:
    """The place the customer pays most often that suits the request, outside the catalogue. A place qualifies when
    they've paid it at least twice and its UPI name contains a word they asked for ("cake" in cakecorner@...), or
    spend insights put it under food. The suggested amount is what they usually pay there."""
    best: tuple[int, int, str] | None = None
    for upi, amounts in me.places.items():
        if upi in skip or len(amounts) < 2:
            continue
        handle = upi.split("@")[0]
        named = any(len(k) >= 3 and k in handle for k in keywords)
        if not named and upi not in me.food_places:
            continue
        rank_key = (int(named), len(amounts), upi)
        if best is None or rank_key > best:
            best = rank_key
    if best is None:
        return None
    name_matched, times, upi = best
    amount = int(statistics.median(me.places[upi]))
    if (max_price is not None and amount > max_price * 100) or (below is not None and amount >= below):
        return None
    w = _weights()
    reasons = [f"You've paid here {times} times", f"You usually pay {rupees(amount)}"]
    return Option(
        "usual",
        None,
        USUAL_ITEM,
        upi,
        upi,
        None,
        None,
        amount,
        0,
        amount,
        w["match"] * name_matched + w["paid_before"] + w["usual_place"],
        reasons,
        True,
        amount <= me.balance,
    )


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
    session: AsyncSession,
    request: ai.Request,
    where: CustomerLocation,
    me: Profile,
    below: int | None,
    limit: int | None = None,
) -> tuple[list[Option], bool]:
    """The best options and whether every match costs more than the wallet holds."""
    rows = (
        await session.execute(
            select(MerchantItem, Merchant)
            .join(Merchant, Merchant.id == MerchantItem.merchant_id)
            .where(Merchant.city == where.city, Merchant.active, MerchantItem.active)
        )
    ).all()
    w = _weights()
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
        # A discount helps the customer, so it counts, but never more than discount_max points: a merchant can't
        # buy the top spot.
        score = w["match"] * relevance + (merchant.rating or 0) * w["rating"]
        score += min(percent * w["discount_per_percent"], w["discount_max"])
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
            score += w["paid_before"]
            reasons.append("You've paid here before")
        if merchant.area == where.area:
            score += w["same_area"]
            reasons.append(f"In {merchant.area}")
        if merchant.rating:
            reasons.append(f"Rated {merchant.rating:.1f}")
        options.append(
            Option(
                "catalogue",
                str(item.id),
                item.name,
                merchant.name,
                merchant.upi_id,
                merchant.area,
                merchant.rating,
                item.price,
                percent,
                net,
                score,
                reasons,
                paid_before,
                net <= me.balance,
                list(item.tags),
            )
        )
    catalogue_upis = {m.upi_id.lower() for _, m in rows}
    usual = usual_place(me, request.keywords, catalogue_upis, request.max_price, below)
    if usual is not None:
        named = any(len(k) >= 3 and k in usual.upi_id.split("@")[0] for k in request.keywords)
        if named or not options:  # a food place that isn't named for the request only fills an empty answer
            options.append(usual)
    options.sort(key=lambda o: (-o.score, o.net))
    limit = limit or int(deals_config()["chat"]["options_per_reply"])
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


def spending_note(me: Profile) -> str | None:
    """Said plainly, by code, when this month's spending is already above a usual month."""
    if not me.over_usual or me.usual_month is None:
        return None
    more = me.spent_this_month - me.usual_month
    return (
        f"Heads up: you've spent {rupees(me.spent_this_month)} at shops and on food this month, {rupees(more)} more "
        "than a usual month. Skipping this one is fine too."
    )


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


def _new_message(customer_id: uuid.UUID, role: str, text: str, at: datetime, **fields: Any) -> DealMessage:
    # created_at is set here, not by the database: both turns share one transaction, whose now() is the same, and
    # the chat must list the customer's message before the reply.
    message = DealMessage(
        id=uuid.uuid4(), customer_id=customer_id, role=role, text_encrypted="", created_at=at, **fields
    )
    message.text_encrypted = get_cipher().encrypt(text, _text_context(message.id))
    return message


@dataclass
class Turn:
    """What one customer message produced, by either path."""

    text: str
    options: list[dict[str, Any]]
    request: dict[str, Any]  # kept on the customer's message, so a follow-up can build on it
    written_by: str
    prompt_version: str | None
    over_budget: bool


def _card_line(option: dict[str, Any]) -> str:
    shop = "one of your usual places" if option.get("kind") == "usual" else option["merchant"]
    return f"{option['item']} at {shop}, {rupees(int(option['net_price']))}"


def _model_view(option_id: str, o: Option) -> dict[str, Any]:
    """An option as the agent sees it: formatted figures, no UPI ID."""
    return {
        "id": option_id,
        "item": o.item,
        "shop": "one of your usual places" if o.kind == "usual" else o.merchant,
        "area": o.area,
        "tags": o.tags,
        "rating": o.rating,
        "price": rupees(o.price),
        "discount": f"{o.discount}%" if o.discount else None,
        "price_after_discount": rupees(o.net) if o.discount else None,
        "reasons": o.reasons,
        "fits_wallet": o.affordable,
    }


async def _agent_turn(
    session: AsyncSession,
    llm: LLMProvider,
    text: str,
    history: list[DealMessage],
    where: CustomerLocation,
    me: Profile,
    words: set[str],
) -> Turn | None:
    """The AI agent holds the conversation; code does the searching and checks its answer (deals_agent.py)."""
    counter = iter(range(1, 1000))

    async def find(req: agent.FindRequest) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
        request = ai.Request("find", req.keywords, req.max_price, False, req.near_me_only)
        below = req.cheaper_than * 100 if req.cheaper_than else None
        options, _ = await rank(session, request, where, me, below, limit=5) if req.keywords else ([], False)
        ids = [f"o{next(counter)}" for _ in options]
        return [_model_view(i, o) for i, o in zip(ids, options, strict=True)], {
            i: o.as_dict() for i, o in zip(ids, options, strict=True)
        }

    async def budget() -> dict[str, Any]:
        return {
            "wallet_balance": rupees(me.balance),
            "usual_payment": rupees(me.typical) if me.typical else None,
            "spent_this_month": rupees(me.spent_this_month),
            "usual_month": rupees(me.usual_month) if me.usual_month else None,
            "spending_more_than_usual": me.over_usual,
        }

    past: list[dict[str, Any]] = []
    earlier_cards: list[str] = []
    for m in history:
        content = message_text(m)
        if m.role == "customer":
            past.append({"role": "user", "content": redact(content)})
        else:
            cards = [_card_line(o) for o in m.options or []]
            earlier_cards += cards
            past.append(
                {"role": "assistant", "content": content + (f" [Cards shown: {'; '.join(cards)}]" if cards else "")}
            )
    result = await agent.run(
        llm,
        agent.Tools(find, budget),
        message=text,
        history=past,
        vocabulary=words,
        city=where.city,
        area=where.area,
        known_figures="\n".join(earlier_cards),
    )
    if result is None:
        return None
    return Turn(
        result.text,
        result.options,
        {"intent": "agent", "keywords": result.keywords, "steps": result.steps, "read_by": f"ai:{llm.model}"},
        f"ai:{llm.model}"[:80],
        agent.PROMPT_VERSION,
        any(not o["affordable"] for o in result.options),
    )


async def _pipeline_turn(
    session: AsyncSession,
    llm: LLMProvider | None,
    text: str,
    history: list[DealMessage],
    where: CustomerLocation,
    me: Profile,
    words: set[str],
) -> Turn:
    """Without the agent: read the message (model or keywords), rank, and word the reply (model or template)."""
    previous_customer = next(
        (m for m in reversed(history) if m.role == "customer" and m.request and m.request.get("keywords")), None
    )
    previous_reply = next((m for m in reversed(history) if m.role == "assistant" and m.options), None)
    prior_request = None
    if previous_customer and previous_customer.request:
        prior_request = {k: previous_customer.request.get(k) for k in ("keywords", "max_price")}
    request, read_by = await ai.understand(llm, text, prior_request, words)

    below = None
    if request.intent == "refine" and prior_request is not None:
        request.keywords = request.keywords or list(prior_request.get("keywords") or [])
        if request.max_price is None and isinstance(prior_request.get("max_price"), int):
            request.max_price = prior_request["max_price"]
        if request.cheaper and previous_reply and previous_reply.options:
            below = min(int(o["net_price"]) for o in previous_reply.options)
        request.intent = "find"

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
                    "item": o.item,
                    "shop": "one of your usual places" if o.kind == "usual" else o.merchant,
                    "price": rupees(o.price),
                    "price_after_discount": rupees(o.net) if o.discount else None,
                    "discount": f"{o.discount}%" if o.discount else None,
                    "reasons": o.reasons,
                }
                for o in options
            ],
        }
        reply_text, written_by = await ai.word_reply(llm, facts, template)
    used_model = written_by != ai.TEMPLATE or read_by != ai.TEMPLATE
    return Turn(
        reply_text,
        [o.as_dict() for o in options],
        {**request.as_dict(), "read_by": read_by},
        written_by,
        ai.PROMPT_VERSION if used_model else None,
        over_budget,
    )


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
    words = await vocabulary(session, where.city)
    me = await profile(session, customer_id)
    llm = await get_llm(session)
    turn = await _agent_turn(session, llm, text, history, where, me, words) if llm is not None else None
    if turn is None:
        turn = await _pipeline_turn(session, llm, text, history, where, me, words)

    # Said by code, whatever the model wrote: not buying is a fine answer too.
    note = spending_note(me) if turn.options else None
    reply_text = f"{turn.text} {note}" if note else turn.text

    asked_at = _now()
    session.add(_new_message(customer_id, "customer", text[:500], asked_at, request=turn.request))
    assistant = _new_message(
        customer_id,
        "assistant",
        reply_text,
        asked_at + timedelta(milliseconds=1),
        options=turn.options,
        written_by=turn.written_by,
        prompt_version=turn.prompt_version,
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
            "request": {k: v for k, v in turn.request.items() if k != "read_by"},
            "items": [o["item_id"] or o["upi_id"] for o in turn.options],
            "reasons": [o["reasons"] for o in turn.options],
            "kinds": [o["kind"] for o in turn.options],
            "over_budget": turn.over_budget,
            "spending_note": note is not None,
            "read_by": turn.request.get("read_by"),
            "written_by": turn.written_by,
            "prompt_version": turn.prompt_version,
        },
    )
    await session.commit()
    return Reply(assistant, reply_text, turn.options, turn.over_budget)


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
