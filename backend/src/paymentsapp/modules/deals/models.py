"""The merchant catalogue the deals assistant recommends from (plan M12).

Every merchant is a real, payable business: its UPI ID exists at the bank, so "Pay" on a recommendation sends real
(mock) money through the normal payment flow. A merchant's UPI ID isn't personal data and is kept in plain text.

A discount is a claim about money, so it goes live only after a second admin approves it (maker-checker), and it
applies only between its start and end dates. Prices are whole paise.
"""

import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    Numeric,
    String,
    UniqueConstraint,
    Uuid,
    func,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column

from paymentsapp.db.base import Base, CreatedAtMixin


class Merchant(CreatedAtMixin, Base):
    __tablename__ = "merchants"
    __table_args__ = (CheckConstraint("rating IS NULL OR rating BETWEEN 0 AND 5", name="rating"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(80), nullable=False)
    upi_id: Mapped[str] = mapped_column(String(80), nullable=False, unique=True)
    city: Mapped[str] = mapped_column(String(40), nullable=False)
    area: Mapped[str] = mapped_column(String(40), nullable=False)
    category: Mapped[str] = mapped_column(String(32), nullable=False)  # a spend insights category
    rating: Mapped[float | None] = mapped_column(Numeric(2, 1, asdecimal=False))
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class MerchantItem(CreatedAtMixin, Base):
    __tablename__ = "merchant_items"
    __table_args__ = (
        CheckConstraint("price > 0", name="price_positive"),
        UniqueConstraint("merchant_id", "name", name="uq_merchant_items_merchant_name"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    merchant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("merchants.id"), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(80), nullable=False)
    price: Mapped[int] = mapped_column(BigInteger, nullable=False)  # paise
    tags: Mapped[list[str]] = mapped_column(ARRAY(String(30)), nullable=False, default=list)  # lower-case words
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)


class MerchantDiscount(CreatedAtMixin, Base):
    """A percentage off every item of a merchant. pending -> approved | rejected; withdrawn when ended early."""

    __tablename__ = "merchant_discounts"
    __table_args__ = (
        CheckConstraint("percent BETWEEN 1 AND 90", name="percent"),
        CheckConstraint("status IN ('pending', 'approved', 'rejected', 'withdrawn')", name="status"),
        CheckConstraint("ends_at > starts_at", name="dates"),
        CheckConstraint("decided_by IS NULL OR decided_by <> proposed_by", name="two_people"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    merchant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("merchants.id"), nullable=False, index=True)
    percent: Mapped[int] = mapped_column(Integer, nullable=False)
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ends_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    status: Mapped[str] = mapped_column(String(10), nullable=False, default="pending")
    reason: Mapped[str] = mapped_column(String(300), nullable=False)
    proposed_by: Mapped[str] = mapped_column(String(64), nullable=False)  # admin ID, or "seed" for demo data
    decided_by: Mapped[str | None] = mapped_column(String(64))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    decision_note: Mapped[str | None] = mapped_column(String(300))
