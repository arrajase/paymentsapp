"""Statements for spend insights (plan M10): copy a customer's wallet payments and, with a STATEMENT consent, their
linked bank account's statement into one shape, categorised.

- Wallet payments are categorised by kind; a merchant payment by its payee.
- Bank lines are read only under an ACTIVE consent, only within its date range. Lines with the app's own escrow or
  operating account are skipped: they are wallet top-ups and withdrawals, already counted from the wallet side.
- Money sent to another app customer's linked UPI ID is "Sent to people", decided without the AI.
- When the consent ends, its bank lines are deleted; when the AI insights consent is withdrawn, everything is.
"""

import asyncio
import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import delete, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from paymentsapp.core.crypto import blind_index
from paymentsapp.core.errors import AppError
from paymentsapp.integrations.bank_gateway import BankError, BankTransaction, ConsentPurpose, ConsentStatus, Direction
from paymentsapp.integrations.registry import bank_plugin, get_aa, get_llm, get_payment_provider
from paymentsapp.modules.audit.service import Actor, record
from paymentsapp.modules.compliance.limits import IST
from paymentsapp.modules.payments.models import Payment
from paymentsapp.modules.statements import categorizer
from paymentsapp.modules.statements.models import SpendTransaction, StatementConsent
from paymentsapp.modules.statements.rules import merchant_handle, rule_category
from paymentsapp.modules.upi.models import UpiLink
from paymentsapp.modules.upi.service import link_upi_id

log = logging.getLogger(__name__)

STATEMENT_PAST_DAYS = 90  # how far back a new consent reaches
STATEMENT_FUTURE_DAYS = 180  # and how long it lasts
SYSTEM_ACTOR = Actor("system", "statements")


def _now() -> datetime:
    return datetime.now(UTC)


def _merchant_key(handle: str) -> str:
    return blind_index("merchant", handle)


@dataclass
class _Row:
    source: str
    source_ref: str
    occurred_on: date
    amount: int
    direction: str
    category: str | None  # None: decided below from the merchant
    category_source: str
    handle: str | None = None
    narration: str | None = None

    @property
    def merchant_key(self) -> str | None:
        return _merchant_key(self.handle) if self.handle else None


# ---- Reading the sources ---------------------------------------------------------------------------------------


async def _wallet_rows(session: AsyncSession, customer_id: uuid.UUID, since: datetime) -> list[_Row]:
    payments = (
        await session.scalars(
            select(Payment).where(
                or_(Payment.customer_id == customer_id, Payment.recipient_customer_id == customer_id),
                Payment.status == "SUCCESS",
                Payment.completed_at >= since,
            )
        )
    ).all()
    rows = []
    for p in payments:
        assert p.completed_at is not None
        day = p.completed_at.astimezone(IST).date()
        received = p.recipient_customer_id == customer_id
        if p.kind == "add_money":
            rows.append(_Row("wallet", str(p.id), day, p.amount, "in", "wallet_topup", "kind"))
        elif p.kind == "withdrawal":
            rows.append(_Row("wallet", str(p.id), day, p.amount, "out", "own_transfer", "kind"))
        elif p.kind == "p2p":
            if received:
                rows.append(_Row("wallet", f"{p.id}:in", day, p.amount, "in", "income", "kind"))
            else:
                rows.append(_Row("wallet", str(p.id), day, p.amount, "out", "transfers", "kind"))
        elif p.kind == "merchant":
            # A merchant's UPI ID is shown in full on the payment (it isn't personal data); only its handle is used.
            handle = merchant_handle(p.counterparty_masked)
            rows.append(_Row("wallet", str(p.id), day, p.amount, "out", None, "", handle=handle))
    return rows


async def _bank_rows(session: AsyncSession, consent: StatementConsent, since: date) -> list[_Row]:
    link = await session.get(UpiLink, consent.upi_link_id)
    if link is None or link.status != "active":
        return []
    plugin = await bank_plugin(session)
    own = {str(v).lower() for k, v in plugin.config.items() if k.endswith("_upi_id")}
    source = await get_aa(session)
    first = max(since, consent.statement_from)
    last = min(datetime.now(IST).date(), consent.statement_to)
    if first > last:
        return []
    lines: list[BankTransaction] = []
    cursor: str | None = None
    while True:
        page = await source.fetch_statement(
            link_upi_id(link), date_from=first, date_to=last, cursor=cursor, limit=500, consent_id=consent.consent_id
        )
        lines.extend(page.items)
        if not page.next_cursor:
            break
        cursor = page.next_cursor
    rows = []
    for t in lines:
        counterparty = (t.counterparty_upi_id or "").lower()
        if t.status.value != "SUCCESS" or counterparty in own:
            continue  # failed, or a wallet top-up or withdrawal already counted from the wallet
        if t.direction == Direction.CREDIT:
            rows.append(_Row("bank", t.transaction_id, t.tran_date, t.amount_paise, "in", "income", "kind"))
            continue
        known_person = counterparty and await session.scalar(
            select(UpiLink.id).where(UpiLink.blind_index == blind_index("upi_id", counterparty)).limit(1)
        )
        if known_person:
            rows.append(_Row("bank", t.transaction_id, t.tran_date, t.amount_paise, "out", "transfers", "kind"))
        else:
            handle = merchant_handle(counterparty)
            rows.append(
                _Row("bank", t.transaction_id, t.tran_date, t.amount_paise, "out", None, "", handle, t.narration)
            )
    return rows


async def _categorise(session: AsyncSession, rows: list[_Row]) -> None:
    """Fill in categories: rules, then the shared dictionary, then the AI model; 'other' when nothing knows."""
    pending = [r for r in rows if r.category is None]
    for r in pending:
        found = rule_category(r.handle, r.narration)
        if found:
            r.category, r.category_source = found, "rule"
    keys = {r.merchant_key for r in pending if r.category is None and r.merchant_key}
    remembered = await categorizer.known(session, {k for k in keys if k})
    unknown: dict[str, categorizer.Unknown] = {}
    for r in pending:
        if r.category is None and r.merchant_key in remembered:
            r.category, r.category_source = remembered[r.merchant_key], "ai"
        elif r.category is None and r.merchant_key and r.handle:
            unknown.setdefault(r.merchant_key, categorizer.Unknown(r.merchant_key, r.handle, r.narration))
    if unknown:
        llm = await get_llm(session)
        learnt = await categorizer.ask_model(session, llm, list(unknown.values())) if llm else {}
        for r in pending:
            if r.category is None and r.merchant_key in learnt:
                r.category, r.category_source = learnt[r.merchant_key], "ai"
    for r in pending:
        if r.category is None:
            r.category, r.category_source = "other", "default"


async def sync(session: AsyncSession, customer_id: uuid.UUID, history_days: int) -> int:
    """Copy new transactions in and categorise them, and retry the AI for merchants left as 'other' before.
    Returns how many transactions the customer now has in the window. Joins the caller's transaction."""
    since_day = datetime.now(IST).date() - timedelta(days=history_days)
    since = datetime.combine(since_day, datetime.min.time(), tzinfo=IST)
    rows = await _wallet_rows(session, customer_id, since)
    consent = await active_consent(session, customer_id)
    if consent is not None:
        try:
            rows += await _bank_rows(session, consent, since_day)
        except BankError as exc:
            # Insights still run on what's already held; the bank lines arrive next time.
            log.warning("could not read the bank statement", extra={"code": exc.code})

    existing = set(
        (
            await session.execute(
                select(SpendTransaction.source, SpendTransaction.source_ref).where(
                    SpendTransaction.customer_id == customer_id
                )
            )
        ).all()
    )
    new = [r for r in rows if (r.source, r.source_ref) not in existing]
    await _categorise(session, new)
    if new:
        await session.execute(
            insert(SpendTransaction)
            .values(
                [
                    {
                        "id": uuid.uuid4(),
                        "customer_id": customer_id,
                        "source": r.source,
                        "source_ref": r.source_ref,
                        "occurred_on": r.occurred_on,
                        "amount": r.amount,
                        "direction": r.direction,
                        "category": r.category,
                        "category_source": r.category_source,
                        "merchant_key": r.merchant_key,
                    }
                    for r in new
                ]
            )
            .on_conflict_do_nothing(constraint="uq_spend_transactions_source_ref")
        )
    await _recategorise_defaults(session, customer_id)
    await session.flush()
    return len(rows)


async def _recategorise_defaults(session: AsyncSession, customer_id: uuid.UUID) -> None:
    """Merchants left as 'other' because no model was available: use what the dictionary has learnt since."""
    stale = (
        await session.scalars(
            select(SpendTransaction).where(
                SpendTransaction.customer_id == customer_id,
                SpendTransaction.category_source == "default",
                SpendTransaction.merchant_key.is_not(None),
            )
        )
    ).all()
    remembered = await categorizer.known(session, {t.merchant_key for t in stale if t.merchant_key})
    for t in stale:
        if t.merchant_key in remembered:
            t.category, t.category_source = remembered[t.merchant_key], "ai"


# ---- STATEMENT consent -------------------------------------------------------------------------------------------


async def active_consent(session: AsyncSession, customer_id: uuid.UUID) -> StatementConsent | None:
    return await session.scalar(
        select(StatementConsent).where(StatementConsent.customer_id == customer_id, StatementConsent.status == "active")
    )


async def open_consent(session: AsyncSession, customer_id: uuid.UUID) -> StatementConsent | None:
    return await session.scalar(
        select(StatementConsent).where(
            StatementConsent.customer_id == customer_id, StatementConsent.status.in_(("pending", "active"))
        )
    )


async def request_consent(session: AsyncSession, customer_id: uuid.UUID, actor: Actor) -> StatementConsent:
    """Ask the bank for permission to read the default linked account's statement. The customer approves it with
    their UPI PIN on the bank's website."""
    existing = await open_consent(session, customer_id)
    if existing is not None:
        return existing
    link = await session.scalar(
        select(UpiLink).where(UpiLink.customer_id == customer_id, UpiLink.status == "active", UpiLink.is_default)
    )
    if link is None:
        raise AppError("NO_LINKED_UPI", "link a UPI ID first, to include that bank account", status_code=409)
    today = datetime.now(IST).date()
    statement_from, statement_to = (
        today - timedelta(days=STATEMENT_PAST_DAYS),
        today + timedelta(days=STATEMENT_FUTURE_DAYS),
    )
    bank = await get_payment_provider(session)
    try:
        consent = await bank.request_consent(
            link_upi_id(link),
            {ConsentPurpose.STATEMENT},
            _now() + timedelta(days=STATEMENT_FUTURE_DAYS),
            statement_from=statement_from,
            statement_to=statement_to,
        )
    except BankError as exc:
        raise AppError("BANK_UNAVAILABLE", "the bank isn't responding; try again in a minute", 503) from exc
    row = StatementConsent(
        customer_id=customer_id,
        upi_link_id=link.id,
        consent_id=consent.consent_id,
        status="pending",
        statement_from=statement_from,
        statement_to=statement_to,
        expires_at=consent.expires_at,
    )
    session.add(row)
    await session.flush()
    await record(
        session,
        actor,
        "statements.consent_requested",
        "customer",
        str(customer_id),
        after={"consent": consent.consent_id},
    )
    return row


async def _end(session: AsyncSession, row: StatementConsent, reason: str, actor: Actor) -> None:
    row.status, row.end_reason, row.ended_at = "ended", reason[:32], _now()
    await session.execute(
        delete(SpendTransaction).where(
            SpendTransaction.customer_id == row.customer_id, SpendTransaction.source == "bank"
        )
    )
    await session.flush()
    await record(session, actor, "statements.consent_ended", "customer", str(row.customer_id), after={"reason": reason})


async def refresh_consent(
    session: AsyncSession, row: StatementConsent, actor: Actor, *, wait: float | None = None
) -> None:
    """Bring a pending or active consent in line with the bank. Joins the caller's transaction. With `wait`, gives
    up after that many seconds (a screen mustn't hang on a slow bank); the webhook and the worker catch up later."""
    if row.status == "ended":
        return
    if row.expires_at <= _now():
        await _end(session, row, "expired", actor)
        return
    bank = await get_payment_provider(session)
    try:
        consent = await asyncio.wait_for(bank.get_consent(row.consent_id), wait)
    except (BankError, TimeoutError):
        return  # checked again next time
    if consent.status == ConsentStatus.ACTIVE and row.status == "pending":
        row.status = "active"
        await record(session, actor, "statements.consent_active", "customer", str(row.customer_id))
    elif consent.status in (ConsentStatus.REJECTED, ConsentStatus.EXPIRED, ConsentStatus.REVOKED):
        await _end(session, row, consent.status.value.lower(), actor)


async def on_consent_updated(session: AsyncSession, consent_id: str) -> bool:
    """A consent.updated event from the bank (webhook or poller). The bank is asked again, not the event trusted."""
    row = await session.scalar(
        select(StatementConsent).where(StatementConsent.consent_id == consent_id).with_for_update()
    )
    if row is None:
        return False
    await refresh_consent(session, row, SYSTEM_ACTOR)
    return True


async def stop_consent(session: AsyncSession, customer_id: uuid.UUID, actor: Actor, reason: str = "customer") -> None:
    """Stop reading the bank statement and delete its lines. Withdrawing at the bank too is up to the customer."""
    row = await open_consent(session, customer_id)
    if row is not None:
        await _end(session, row, reason, actor)


async def purge(session: AsyncSession, customer_id: uuid.UUID, actor: Actor) -> None:
    """The AI insights consent was withdrawn: stop reading the bank and delete every copied transaction."""
    await stop_consent(session, customer_id, actor, reason="insights_off")
    await session.execute(delete(SpendTransaction).where(SpendTransaction.customer_id == customer_id))
    await session.flush()


async def transactions(session: AsyncSession, customer_id: uuid.UUID, since: date) -> list[SpendTransaction]:
    return list(
        (
            await session.scalars(
                select(SpendTransaction)
                .where(SpendTransaction.customer_id == customer_id, SpendTransaction.occurred_on >= since)
                .order_by(SpendTransaction.occurred_on)
            )
        ).all()
    )
