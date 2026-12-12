"""Admin API: the deals assistant's merchant catalogue and its discounts (plan M12, M16)."""

import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field

from paymentsapp.api.deps import CurrentAdmin, DbSession, admin_ip_allowed, require_roles
from paymentsapp.modules.admin.service import AdminContext, AdminRole
from paymentsapp.modules.deals import catalogue
from paymentsapp.modules.deals.models import MerchantDiscount

router = APIRouter(prefix="/admin/v1", dependencies=[Depends(admin_ip_allowed)], tags=["admin"])

Proposer = Annotated[AdminContext, Depends(require_roles(AdminRole.PLATFORM_ADMIN, AdminRole.OPERATIONS))]
# Discounts are claims about money customers are told: approved by compliance or a security approver.
Approver = Annotated[AdminContext, Depends(require_roles(AdminRole.COMPLIANCE, AdminRole.SECURITY_APPROVER))]


class ItemOut(BaseModel):
    id: uuid.UUID
    name: str
    price: int  # paise
    tags: list[str]
    active: bool


class DiscountOut(BaseModel):
    id: uuid.UUID
    percent: int
    starts_at: datetime
    ends_at: datetime
    status: str
    reason: str
    proposed_by: str
    decided_by: str | None
    decided_at: datetime | None
    decision_note: str | None
    live: bool  # approved and within its dates now


class MerchantOut(BaseModel):
    id: uuid.UUID
    name: str
    upi_id: str
    city: str
    area: str
    category: str
    rating: float | None
    active: bool
    items: list[ItemOut]
    discounts: list[DiscountOut]


class ProposeDiscount(BaseModel):
    model_config = ConfigDict(extra="forbid")

    percent: int = Field(ge=1, le=90)
    days: int = Field(ge=1, le=365)
    reason: str = Field(min_length=1, max_length=300)


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    note: str | None = Field(default=None, max_length=300)


def _discount_out(d: MerchantDiscount, now: datetime) -> DiscountOut:
    return DiscountOut(
        id=d.id,
        percent=d.percent,
        starts_at=d.starts_at,
        ends_at=d.ends_at,
        status=d.status,
        reason=d.reason,
        proposed_by=d.proposed_by,
        decided_by=d.decided_by,
        decided_at=d.decided_at,
        decision_note=d.decision_note,
        live=d.status == "approved" and d.starts_at <= now < d.ends_at,
    )


@router.get("/merchants", response_model=list[MerchantOut])
async def merchants(_: CurrentAdmin, session: DbSession) -> list[MerchantOut]:
    now = catalogue._now()
    return [
        MerchantOut(
            id=v.merchant.id,
            name=v.merchant.name,
            upi_id=v.merchant.upi_id,
            city=v.merchant.city,
            area=v.merchant.area,
            category=v.merchant.category,
            rating=v.merchant.rating,
            active=v.merchant.active,
            items=[ItemOut(id=i.id, name=i.name, price=i.price, tags=list(i.tags), active=i.active) for i in v.items],
            discounts=[_discount_out(d, now) for d in v.discounts],
        )
        for v in await catalogue.list_merchants(session)
    ]


@router.post("/merchants/{merchant_id}/discounts", response_model=DiscountOut, status_code=201)
async def propose(merchant_id: uuid.UUID, body: ProposeDiscount, admin: Proposer, session: DbSession) -> DiscountOut:
    discount = await catalogue.propose_discount(session, admin, merchant_id, body.percent, body.days, body.reason)
    return _discount_out(discount, catalogue._now())


@router.post("/discounts/{discount_id}/approve", response_model=DiscountOut)
async def approve(discount_id: uuid.UUID, body: Decision, admin: Approver, session: DbSession) -> DiscountOut:
    return _discount_out(
        await catalogue.decide_discount(session, admin, discount_id, True, body.note), catalogue._now()
    )


@router.post("/discounts/{discount_id}/reject", response_model=DiscountOut)
async def reject(discount_id: uuid.UUID, body: Decision, admin: Approver, session: DbSession) -> DiscountOut:
    return _discount_out(
        await catalogue.decide_discount(session, admin, discount_id, False, body.note), catalogue._now()
    )


@router.post("/discounts/{discount_id}/withdraw", response_model=DiscountOut)
async def withdraw(discount_id: uuid.UUID, admin: Proposer, session: DbSession) -> DiscountOut:
    return _discount_out(await catalogue.withdraw_discount(session, admin, discount_id), catalogue._now())
