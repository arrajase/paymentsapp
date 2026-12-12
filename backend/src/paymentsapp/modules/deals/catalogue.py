"""The merchant catalogue (plan M12): demo data loading, and discounts with maker-checker approval.

Discounts are claims about money a customer will be told, so the admin who proposes one can't approve it, and only
approved discounts inside their dates are ever shown or used for ranking. Demo discounts from
config/demo_merchants.yaml are loaded as approved by the seed itself ("seed"), which the audit log records.
"""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paymentsapp.core.config import load_yaml_config
from paymentsapp.core.errors import AppError
from paymentsapp.modules.admin.service import AdminContext
from paymentsapp.modules.audit.service import SYSTEM, record
from paymentsapp.modules.deals.models import Merchant, MerchantDiscount, MerchantItem
from paymentsapp.modules.statements.rules import get_insights_config

SEED = "seed"
MIN_REASON = 10


def _now() -> datetime:
    return datetime.now(UTC)


@lru_cache
def deals_config() -> dict[str, Any]:
    return load_yaml_config("deals")


def locations() -> dict[str, list[str]]:
    return {city: list(areas) for city, areas in deals_config()["locations"].items()}


# ---- Demo data -------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class DemoMerchant:
    name: str
    handle: str
    mobile: str
    city: str
    area: str
    category: str
    rating: float | None
    discount_percent: int | None
    items: list[tuple[str, int, list[str]]]  # (name, price in paise, tags)

    @property
    def upi_id(self) -> str:
        return f"{self.handle}@okmockbank"


def load_demo_merchants() -> list[DemoMerchant]:
    """config/demo_merchants.yaml, checked against the known locations and categories."""
    places = locations()
    categories = get_insights_config().categories
    merchants = []
    for m in load_yaml_config("demo_merchants")["merchants"]:
        if m["area"] not in places.get(m["city"], []):
            raise ValueError(f"demo_merchants.yaml: {m['name']} is in an unknown location")
        if m["category"] not in categories or not categories[m["category"]].spend:
            raise ValueError(f"demo_merchants.yaml: {m['name']} has an unknown category")
        if not str(m["handle"]).isalnum():
            raise ValueError(f"demo_merchants.yaml: handle {m['handle']} must be letters and digits only")
        merchants.append(
            DemoMerchant(
                name=str(m["name"]),
                handle=str(m["handle"]).lower(),
                mobile=str(m["mobile"]),
                city=str(m["city"]),
                area=str(m["area"]),
                category=str(m["category"]),
                rating=float(m["rating"]) if m.get("rating") is not None else None,
                discount_percent=int(m["discount_percent"]) if m.get("discount_percent") else None,
                items=[
                    (str(i["name"]), int(round(float(i["price"]) * 100)), [str(t).lower() for t in i["tags"]])
                    for i in m["items"]
                ],
            )
        )
    return merchants


async def load_into_catalogue(session: AsyncSession, merchants: list[DemoMerchant]) -> dict[str, int]:
    """Create or update merchants and items by UPI ID and item name; add a demo discount if none is current.
    The caller commits."""
    counts = {"merchants": 0, "items": 0, "discounts": 0}
    now = _now()
    for demo in merchants:
        merchant = await session.scalar(select(Merchant).where(Merchant.upi_id == demo.upi_id))
        if merchant is None:
            merchant = Merchant(
                upi_id=demo.upi_id, name=demo.name, city=demo.city, area=demo.area, category=demo.category
            )
            session.add(merchant)
            counts["merchants"] += 1
        merchant.name, merchant.city, merchant.area = demo.name, demo.city, demo.area
        merchant.category, merchant.rating, merchant.active, merchant.updated_at = demo.category, demo.rating, True, now
        await session.flush()
        for name, price, tags in demo.items:
            item = await session.scalar(
                select(MerchantItem).where(MerchantItem.merchant_id == merchant.id, MerchantItem.name == name)
            )
            if item is None:
                session.add(MerchantItem(merchant_id=merchant.id, name=name, price=price, tags=tags, active=True))
                counts["items"] += 1
            else:
                item.price, item.tags, item.active = price, tags, True
        if demo.discount_percent and await current_discount(session, merchant.id) is None:
            session.add(
                MerchantDiscount(
                    merchant_id=merchant.id,
                    percent=demo.discount_percent,
                    starts_at=now,
                    ends_at=now + timedelta(days=int(deals_config()["discounts"]["max_days"])),
                    status="approved",
                    reason="Demo data from config/demo_merchants.yaml",
                    proposed_by=SEED,
                    decided_by="seed-file",
                    decided_at=now,
                )
            )
            counts["discounts"] += 1
    await session.flush()
    await record(session, SYSTEM, "deals.demo_catalogue_loaded", "merchant_catalogue", None, after=counts)
    return counts


# ---- Discounts -------------------------------------------------------------------------------------------------


async def current_discount(session: AsyncSession, merchant_id: uuid.UUID) -> MerchantDiscount | None:
    """The approved discount in force now, if any (the largest, should two overlap)."""
    now = _now()
    return await session.scalar(
        select(MerchantDiscount)
        .where(
            MerchantDiscount.merchant_id == merchant_id,
            MerchantDiscount.status == "approved",
            MerchantDiscount.starts_at <= now,
            MerchantDiscount.ends_at > now,
        )
        .order_by(MerchantDiscount.percent.desc())
        .limit(1)
    )


async def propose_discount(
    session: AsyncSession, admin: AdminContext, merchant_id: uuid.UUID, percent: int, days: int, reason: str
) -> MerchantDiscount:
    limits = deals_config()["discounts"]
    if not 1 <= percent <= int(limits["max_percent"]):
        raise AppError("INVALID_DISCOUNT", f"a discount must be 1-{limits['max_percent']}%", status_code=422)
    if not 1 <= days <= int(limits["max_days"]):
        raise AppError("INVALID_DISCOUNT", f"a discount can last 1-{limits['max_days']} days", status_code=422)
    if len(reason.strip()) < MIN_REASON:
        raise AppError("INVALID_DISCOUNT", f"give a reason of at least {MIN_REASON} characters", status_code=422)
    merchant = await session.get(Merchant, merchant_id)
    if merchant is None:
        raise AppError("NOT_FOUND", "no such merchant", status_code=404)
    now = _now()
    discount = MerchantDiscount(
        merchant_id=merchant.id,
        percent=percent,
        starts_at=now,
        ends_at=now + timedelta(days=days),
        status="pending",
        reason=reason.strip(),
        proposed_by=str(admin.user.id),
    )
    session.add(discount)
    await session.flush()
    await record(
        session,
        admin.actor,
        "deals.discount_proposed",
        "merchant",
        str(merchant.id),
        after={"discount": str(discount.id), "percent": percent, "days": days, "reason": discount.reason},
    )
    await session.commit()
    return discount


async def decide_discount(
    session: AsyncSession, admin: AdminContext, discount_id: uuid.UUID, approve: bool, note: str | None
) -> MerchantDiscount:
    discount = await session.get(MerchantDiscount, discount_id, with_for_update=True)
    if discount is None:
        raise AppError("NOT_FOUND", "no such discount", status_code=404)
    if discount.status != "pending":
        raise AppError("NOT_PENDING", f"this discount is already {discount.status}", status_code=409)
    if discount.proposed_by == str(admin.user.id):
        raise AppError("SAME_ADMIN", "a different admin must decide this discount", status_code=403)
    if not approve and not (note or "").strip():
        raise AppError("NOTE_REQUIRED", "say why it is rejected", status_code=422)
    now = _now()
    discount.status = "approved" if approve else "rejected"
    discount.decided_by, discount.decided_at = str(admin.user.id), now
    discount.decision_note = (note or "").strip() or None
    if approve and discount.starts_at < now:
        # It runs for the days asked for, counted from approval.
        discount.ends_at = now + (discount.ends_at - discount.starts_at)
        discount.starts_at = now
    await session.flush()
    await record(
        session,
        admin.actor,
        "deals.discount_approved" if approve else "deals.discount_rejected",
        "merchant",
        str(discount.merchant_id),
        after={"discount": str(discount.id), "percent": discount.percent, "note": discount.decision_note},
    )
    await session.commit()
    return discount


async def withdraw_discount(session: AsyncSession, admin: AdminContext, discount_id: uuid.UUID) -> MerchantDiscount:
    discount = await session.get(MerchantDiscount, discount_id, with_for_update=True)
    if discount is None:
        raise AppError("NOT_FOUND", "no such discount", status_code=404)
    if discount.status not in ("pending", "approved"):
        raise AppError("NOT_ACTIVE", f"this discount is already {discount.status}", status_code=409)
    discount.status = "withdrawn"
    discount.ends_at = max(_now(), discount.starts_at + timedelta(seconds=1))
    await session.flush()
    await record(
        session,
        admin.actor,
        "deals.discount_withdrawn",
        "merchant",
        str(discount.merchant_id),
        after={"discount": str(discount.id)},
    )
    await session.commit()
    return discount


# ---- Reading ---------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class MerchantView:
    merchant: Merchant
    items: list[MerchantItem]
    discounts: list[MerchantDiscount]


async def list_merchants(session: AsyncSession) -> list[MerchantView]:
    merchants = (await session.scalars(select(Merchant).order_by(Merchant.city, Merchant.area, Merchant.name))).all()
    items = (await session.scalars(select(MerchantItem).order_by(MerchantItem.price))).all()
    discounts = (await session.scalars(select(MerchantDiscount).order_by(MerchantDiscount.created_at.desc()))).all()
    return [
        MerchantView(
            m,
            [i for i in items if i.merchant_id == m.id],
            [d for d in discounts if d.merchant_id == m.id],
        )
        for m in merchants
    ]
