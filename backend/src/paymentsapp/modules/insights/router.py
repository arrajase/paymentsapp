"""Customer API: AI spend insights (plan M10, M11). Turned on and off with the ai_insights consent
(POST or DELETE /v1/consents/ai_insights)."""

import uuid

from fastapi import APIRouter, status
from sqlalchemy.ext.asyncio import AsyncSession

from paymentsapp.api.deps import CurrentCustomer, DbSession
from paymentsapp.core.errors import AppError
from paymentsapp.integrations.registry import get_bank_website
from paymentsapp.modules.consent import service as consent
from paymentsapp.modules.controls.service import get_value
from paymentsapp.modules.insights import service
from paymentsapp.modules.insights.schemas import (
    BankOut,
    CardOut,
    CategoryOut,
    FactOut,
    FeedbackIn,
    InsightsOut,
    NoticeOut,
    SummaryOut,
)
from paymentsapp.modules.statements import service as statements
from paymentsapp.modules.statements.rules import get_insights_config
from paymentsapp.modules.upi.models import UpiLink

router = APIRouter(prefix="/v1/insights", tags=["customer"])
BANK_WAIT_SECONDS = 5.0  # the screen shows "pending" rather than wait longer on the bank


async def _bank(session: AsyncSession, customer_id: uuid.UUID) -> BankOut:
    row = await statements.open_consent(session, customer_id)
    if row is None:
        return BankOut(status="none", upi_id_masked=None, approve_at=None)
    link = await session.get(UpiLink, row.upi_link_id)
    return BankOut(
        status="pending" if row.status == "pending" else "active",
        upi_id_masked=link.upi_id_masked if link else None,
        approve_at=await get_bank_website(session) if row.status == "pending" else None,
    )


async def _view(session: AsyncSession, customer: CurrentCustomer, *, first_run: bool) -> InsightsOut:
    customer_id = customer.customer.id
    if not await get_value(session, "ai_insights"):
        raise AppError("FEATURE_OFF", "spend insights are paused; please try again later", status_code=503)
    notice = consent.notices()[consent.AI_INSIGHTS]
    notice_out = NoticeOut(purpose=notice.purpose, version=notice.version, title=notice.title, summary=notice.summary)
    if not await consent.is_granted(session, customer_id, consent.AI_INSIGHTS):
        return InsightsOut(
            enabled=False,
            notice=notice_out,
            bank=BankOut(status="none", upi_id_masked=None, approve_at=None),
            last_updated=None,
            summary=None,
            cards=[],
        )
    pending = await statements.open_consent(session, customer_id)
    if pending is not None:
        became_active = pending.status == "pending"
        await statements.refresh_consent(session, pending, customer.actor, wait=BANK_WAIT_SECONDS)
        became_active = became_active and pending.status == "active"
        await session.commit()
    else:
        became_active = False
    last = await service.last_run(session, customer_id)
    if first_run and (last is None or became_active):
        last = await service.run(session, customer_id, "first")
    cfg = get_insights_config()
    figures = await service.summary(session, customer_id)
    total = figures.spend_this_month
    cards = await service.current_cards(session, customer_id)
    return InsightsOut(
        enabled=True,
        notice=notice_out,
        bank=await _bank(session, customer_id),
        last_updated=last.created_at if last else None,
        summary=SummaryOut(
            month=figures.month,
            spend_this_month=total,
            spend_same_days_last_month=figures.spend_same_days_last_month,
            categories=[
                CategoryOut(category=c, label=cfg.label(c), amount=a, share=round(a * 100 / total) if total else 0)
                for c, a in figures.by_category
            ],
        ),
        cards=[
            CardOut(
                id=c.id,
                detector=c.detector,
                title=c.title,
                body=c.body,
                facts=[FactOut(**f) for f in c.facts],
                written_by="template" if c.written_by == "template" else "ai",
                created_at=c.created_at,
            )
            for c in cards
        ],
    )


@router.get("", response_model=InsightsOut)
async def insights(customer: CurrentCustomer, session: DbSession) -> InsightsOut:
    """The customer's insight cards and this month's spending by category. The first visit builds them."""
    return await _view(session, customer, first_run=True)


@router.post("/refresh", response_model=InsightsOut)
async def refresh(customer: CurrentCustomer, session: DbSession) -> InsightsOut:
    await service.require_enabled(session, customer.customer.id)
    await service.refresh(session, customer.customer.id)
    return await _view(session, customer, first_run=False)


@router.post("/{insight_id}/feedback", status_code=status.HTTP_204_NO_CONTENT)
async def feedback(insight_id: uuid.UUID, body: FeedbackIn, customer: CurrentCustomer, session: DbSession) -> None:
    await service.feedback(session, customer.customer.id, insight_id, body.useful)


@router.post("/bank", response_model=BankOut, status_code=status.HTTP_201_CREATED)
async def include_bank(customer: CurrentCustomer, session: DbSession) -> BankOut:
    """Ask the bank for permission to read the default linked account's statement. Approve it with the UPI PIN
    under App Permissions on the bank's website."""
    await service.require_enabled(session, customer.customer.id)
    await statements.request_consent(session, customer.customer.id, customer.actor)
    await session.commit()
    return await _bank(session, customer.customer.id)


@router.delete("/bank", status_code=status.HTTP_204_NO_CONTENT)
async def exclude_bank(customer: CurrentCustomer, session: DbSession) -> None:
    """Stop reading the bank statement and delete the lines copied from it."""
    await statements.stop_consent(session, customer.customer.id, customer.actor)
    await session.commit()
