"""Customers' transactions in one shape for spend insights, the merchant category dictionary, and STATEMENT
consents for reading linked bank accounts (plan M10).

Rows here are copies held only for insights: they are deleted when the customer withdraws the AI insights consent,
and rows from a bank statement are deleted when its STATEMENT consent ends (plan M9). Only what insights need is
kept: no counterparty or narration text, just a keyed hash of the merchant; the merchant dictionary is keyed the
same way, so it holds no merchant text either.
"""

import uuid
from datetime import date, datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    String,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from paymentsapp.db.base import Base, CreatedAtMixin


class SpendTransaction(CreatedAtMixin, Base):
    __tablename__ = "spend_transactions"
    __table_args__ = (
        CheckConstraint("source IN ('wallet', 'bank')", name="source"),
        CheckConstraint("direction IN ('in', 'out')", name="direction"),
        CheckConstraint("amount > 0", name="amount_positive"),
        # The same wallet payment or bank line is copied once.
        UniqueConstraint("customer_id", "source", "source_ref", name="uq_spend_transactions_source_ref"),
        Index("ix_spend_transactions_customer_id_occurred_on", "customer_id", "occurred_on"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    customer_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("customers.id"), nullable=False)
    source: Mapped[str] = mapped_column(String(8), nullable=False)
    source_ref: Mapped[str] = mapped_column(String(80), nullable=False)  # payment ID or bank transaction ID
    occurred_on: Mapped[date] = mapped_column(Date, nullable=False)  # IST
    amount: Mapped[int] = mapped_column(BigInteger, nullable=False)  # paise
    direction: Mapped[str] = mapped_column(String(3), nullable=False)
    category: Mapped[str] = mapped_column(String(32), nullable=False)
    category_source: Mapped[str] = mapped_column(String(8), nullable=False)  # "rule", "ai", "kind" or "default"
    # A keyed hash of the merchant, to spot repeat payments. No merchant text is kept: cards never name merchants.
    merchant_key: Mapped[str | None] = mapped_column(String(64))


class MerchantCategory(CreatedAtMixin, Base):
    """What category a merchant is, learnt once and reused for every customer."""

    __tablename__ = "merchant_categories"

    merchant_key: Mapped[str] = mapped_column(String(64), primary_key=True)  # keyed hash of the merchant handle
    category: Mapped[str] = mapped_column(String(32), nullable=False)
    decided_by: Mapped[str] = mapped_column(String(64), nullable=False)  # "ai:<model>"


class StatementConsent(CreatedAtMixin, Base):
    """Permission, approved by the customer at the bank, to read their linked account's statement for insights.

    pending: waiting for approval at the bank. active: readable. ended: rejected, expired, revoked, or stopped by
    the customer.
    """

    __tablename__ = "statement_consents"
    __table_args__ = (
        CheckConstraint("status IN ('pending', 'active', 'ended')", name="status"),
        Index(
            "uq_statement_consents_one_open",
            "customer_id",
            unique=True,
            postgresql_where=text("status IN ('pending', 'active')"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    customer_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("customers.id"), nullable=False, index=True)
    upi_link_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("upi_links.id"), nullable=False)
    consent_id: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    status: Mapped[str] = mapped_column(String(8), nullable=False, default="pending")
    end_reason: Mapped[str | None] = mapped_column(String(32))
    statement_from: Mapped[date] = mapped_column(Date, nullable=False)
    statement_to: Mapped[date] = mapped_column(Date, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
