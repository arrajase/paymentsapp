"""Spend insights (plan M11): one customer's cards, kept current.

A run: copy and categorise the customer's transactions (statements), compute findings in code (analysis), keep
the most important, have new or changed ones written up (spend_insights_agent), and retire cards whose finding is
no longer true. Runs happen on the customer's first visit, when they pull to refresh (rate-limited), and nightly
from the worker. Nothing runs without the ai_insights feature switch and the customer's AI insights consent.
"""

import uuid
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from paymentsapp.ai.agents import spend_insights_agent as agent
from paymentsapp.core.errors import AppError
from paymentsapp.integrations.registry import get_llm
from paymentsapp.modules.audit.service import Actor, record
from paymentsapp.modules.compliance.limits import IST
from paymentsapp.modules.consent import service as consent
from paymentsapp.modules.controls.service import get_value
from paymentsapp.modules.insights.analysis import Finding, Summary, Tx, find, summarise
from paymentsapp.modules.insights.models import Insight, InsightFeedback, InsightRun
from paymentsapp.modules.payments.models import Payment
from paymentsapp.modules.statements import service as statements
from paymentsapp.modules.statements.models import SpendTransaction
from paymentsapp.modules.statements.rules import get_insights_config
from paymentsapp.modules.wallet import ledger


def _now() -> datetime:
    return datetime.now(UTC)


async def require_enabled(session: AsyncSession, customer_id: uuid.UUID) -> None:
    if not await get_value(session, "ai_insights"):
        raise AppError("FEATURE_OFF", "spend insights are paused; please try again later", status_code=503)
    if not await consent.is_granted(session, customer_id, consent.AI_INSIGHTS):
        raise AppError("CONSENT_REQUIRED", "turn on AI spend insights in Privacy and consents first", 403)


async def _last_wallet_payment(session: AsyncSession, customer_id: uuid.UUID) -> date | None:
    """When money last left the wallet, or when it was first funded if nothing has: for the idle-balance card."""
    last_out = await session.scalar(
        select(func.max(Payment.completed_at)).where(
            Payment.customer_id == customer_id,
            Payment.status == "SUCCESS",
            Payment.kind.in_(("merchant", "withdrawal", "p2p")),
        )
    )
    first_in = await session.scalar(
        select(func.min(Payment.completed_at)).where(
            Payment.customer_id == customer_id, Payment.status == "SUCCESS", Payment.kind == "add_money"
        )
    )
    when = last_out or first_in
    return when.astimezone(IST).date() if when else None


async def _disliked(session: AsyncSession, customer_id: uuid.UUID) -> tuple[set[str], set[str]]:
    """Cards the customer marked "not useful" in the last 30 days: their detectors (ranked lower) and their exact
    findings (not shown again while the numbers stay the same)."""
    rows = await session.execute(
        select(InsightFeedback.detector, Insight.fingerprint)
        .join(Insight, Insight.id == InsightFeedback.insight_id)
        .where(
            InsightFeedback.customer_id == customer_id,
            InsightFeedback.useful.is_(False),
            InsightFeedback.created_at > _now() - timedelta(days=30),
        )
    )
    pairs = rows.all()
    return {d for d, _ in pairs}, {f for _, f in pairs}


async def current_cards(session: AsyncSession, customer_id: uuid.UUID) -> list[Insight]:
    limit = get_insights_config().cards["max_per_run"]
    rows = await session.scalars(
        select(Insight)
        .where(Insight.customer_id == customer_id, Insight.expires_at > _now())
        .order_by(Insight.score.desc(), Insight.created_at.desc())
        .limit(limit)
    )
    return list(rows.all())


async def run(session: AsyncSession, customer_id: uuid.UUID, trigger: str) -> InsightRun:
    """Bring one customer's cards up to date. Commits."""
    cfg = get_insights_config()
    today = datetime.now(IST).date()
    count = await statements.sync(session, customer_id, cfg.cards["history_days"])
    rows = await statements.transactions(session, customer_id, today - timedelta(days=cfg.cards["history_days"]))
    txs = [Tx(r.occurred_on, r.amount, r.direction, r.category, r.merchant_key) for r in rows]
    balance = await ledger.wallet_balance(session, customer_id)
    findings = find(txs, today, balance, await _last_wallet_payment(session, customer_id), cfg)
    disliked_detectors, disliked_findings = await _disliked(session, customer_id)
    findings = [f for f in findings if f.fingerprint not in disliked_findings]
    for f in findings:
        if f.detector in disliked_detectors:
            f.score //= 2
    chosen: list[Finding] = sorted(findings, key=lambda f: -f.score)[: cfg.cards["max_per_run"]]

    now = _now()
    current = {c.subject: c for c in await current_cards_all(session, customer_id)}
    unchanged = {f.subject for f in chosen if f.subject in current and current[f.subject].fingerprint == f.fingerprint}
    fresh = [f for f in chosen if f.subject not in unchanged]
    # Retire cards whose finding changed or is no longer among the current ones.
    retire = [c.id for subject, c in current.items() if subject not in unchanged]
    if retire:
        await session.execute(update(Insight).where(Insight.id.in_(retire)).values(expires_at=now))

    llm = await get_llm(session) if fresh else None
    cards, note = await agent.write(llm, fresh)
    writers = {c.written_by for c in cards}
    run_row = InsightRun(
        customer_id=customer_id,
        trigger=trigger,
        transactions=count,
        cards=len(cards),
        writer=(next(iter(writers)) if len(writers) == 1 else "mixed") if cards else "none",
        note=note,
    )
    session.add(run_row)
    await session.flush()
    expires = now + timedelta(days=cfg.cards["expires_after_days"])
    for card in cards:
        f = card.finding
        session.add(
            Insight(
                customer_id=customer_id,
                run_id=run_row.id,
                detector=f.detector,
                subject=f.subject[:80],
                fingerprint=f.fingerprint,
                score=f.score,
                title=card.title[:80],
                body=card.body[:300],
                facts=[{"label": k, "value": v} for k, v in f.facts.items()],
                written_by=card.written_by,
                prompt_version=agent.PROMPT_VERSION if card.written_by != agent.TEMPLATE else None,
                expires_at=expires,
            )
        )
    await session.commit()
    return run_row


async def current_cards_all(session: AsyncSession, customer_id: uuid.UUID) -> list[Insight]:
    rows = await session.scalars(select(Insight).where(Insight.customer_id == customer_id, Insight.expires_at > _now()))
    return list(rows.all())


async def last_run(session: AsyncSession, customer_id: uuid.UUID) -> InsightRun | None:
    return await session.scalar(
        select(InsightRun).where(InsightRun.customer_id == customer_id).order_by(InsightRun.created_at.desc()).limit(1)
    )


async def refresh(session: AsyncSession, customer_id: uuid.UUID) -> InsightRun:
    limit = get_insights_config().refreshes_per_hour
    recent = await session.scalar(
        select(func.count()).where(
            InsightRun.customer_id == customer_id,
            InsightRun.trigger == "refresh",
            InsightRun.created_at > _now() - timedelta(hours=1),
        )
    )
    if (recent or 0) >= limit:
        raise AppError(
            "RATE_LIMITED",
            f"insights can be refreshed {limit} times an hour; try again later",
            429,
            headers={"Retry-After": "600"},
        )
    return await run(session, customer_id, "refresh")


async def summary(session: AsyncSession, customer_id: uuid.UUID) -> Summary:
    cfg = get_insights_config()
    today = datetime.now(IST).date()
    rows = await statements.transactions(session, customer_id, today - timedelta(days=62))
    return summarise([Tx(r.occurred_on, r.amount, r.direction, r.category, r.merchant_key) for r in rows], today, cfg)


async def feedback(session: AsyncSession, customer_id: uuid.UUID, insight_id: uuid.UUID, useful: bool) -> None:
    card = await session.get(Insight, insight_id)
    if card is None or card.customer_id != customer_id:
        raise AppError("NOT_FOUND", "no such insight", status_code=404)
    existing = await session.get(InsightFeedback, insight_id)
    if existing is None:
        session.add(
            InsightFeedback(insight_id=insight_id, customer_id=customer_id, detector=card.detector, useful=useful)
        )
    else:
        existing.useful = useful
    if not useful:
        card.expires_at = _now()  # hide it; the same kind of card ranks lower for a month
    await session.commit()


async def due_for_nightly(session: AsyncSession, limit: int) -> list[uuid.UUID]:
    """Customers with the consent whose last run was before today (IST)."""
    from paymentsapp.modules.consent.models import ConsentRecord

    start_of_day = datetime.combine(datetime.now(IST).date(), datetime.min.time(), tzinfo=IST)
    latest = (
        select(InsightRun.customer_id, func.max(InsightRun.created_at).label("at"))
        .group_by(InsightRun.customer_id)
        .subquery()
    )
    rows = await session.execute(
        select(ConsentRecord.customer_id)
        .outerjoin(latest, latest.c.customer_id == ConsentRecord.customer_id)
        .where(
            ConsentRecord.purpose == consent.AI_INSIGHTS,
            ConsentRecord.withdrawn_at.is_(None),
            (latest.c.at.is_(None)) | (latest.c.at < start_of_day),
        )
        .limit(limit)
    )
    return [r[0] for r in rows.all()]


async def purge(session: AsyncSession, customer_id: uuid.UUID, actor: Actor) -> None:
    """The AI insights consent was withdrawn: delete everything held only for insights (plan M9). Joins the
    caller's transaction."""
    await session.execute(delete(InsightFeedback).where(InsightFeedback.customer_id == customer_id))
    await session.execute(delete(Insight).where(Insight.customer_id == customer_id))
    await session.execute(delete(InsightRun).where(InsightRun.customer_id == customer_id))
    await statements.purge(session, customer_id, actor)
    await record(session, actor, "insights.purged", "customer", str(customer_id))


async def held_transactions(session: AsyncSession, customer_id: uuid.UUID) -> int:
    return int(await session.scalar(select(func.count()).where(SpendTransaction.customer_id == customer_id)) or 0)
