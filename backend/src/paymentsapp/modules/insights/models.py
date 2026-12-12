"""Spend insight cards, the runs that made them, and customers' feedback on them (plan M11).

Each card keeps the exact figures it was written from and which model and prompt version wrote it, so "How was
this calculated?" shows what was really used, and so a regulator's "what did this customer see, and why?" can be
answered (plan 8.7). Everything here is deleted when the customer withdraws the AI insights consent.
"""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, Boolean, CheckConstraint, DateTime, ForeignKey, Index, Integer, String, Uuid
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from paymentsapp.db.base import Base, CreatedAtMixin


class InsightRun(CreatedAtMixin, Base):
    __tablename__ = "insight_runs"
    __table_args__ = (
        CheckConstraint("trigger IN ('first', 'refresh', 'nightly')", name="trigger"),
        Index("ix_insight_runs_customer_id_created_at", "customer_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    customer_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("customers.id"), nullable=False)
    trigger: Mapped[str] = mapped_column(String(8), nullable=False)
    transactions: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    cards: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    writer: Mapped[str] = mapped_column(String(80), nullable=False, default="template")  # "ai:<model>" or "template"
    note: Mapped[str | None] = mapped_column(String(200))  # why the AI wasn't used, for example


class Insight(CreatedAtMixin, Base):
    __tablename__ = "insights"
    __table_args__ = (Index("ix_insights_customer_id_created_at", "customer_id", "created_at"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    customer_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("customers.id"), nullable=False)
    run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("insight_runs.id", ondelete="CASCADE"), nullable=False)
    detector: Mapped[str] = mapped_column(String(32), nullable=False)
    # What the card is about (one current card per subject), and a hash that changes when its numbers do.
    subject: Mapped[str] = mapped_column(String(80), nullable=False)
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    score: Mapped[int] = mapped_column(BigInteger, nullable=False)
    title: Mapped[str] = mapped_column(String(80), nullable=False)
    body: Mapped[str] = mapped_column(String(300), nullable=False)
    # The figures behind the card, as shown in "How was this calculated?": [{"label", "value"}].
    facts: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False)
    written_by: Mapped[str] = mapped_column(String(80), nullable=False)  # "ai:<model>" or "template"
    prompt_version: Mapped[str | None] = mapped_column(String(32))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class InsightFeedback(CreatedAtMixin, Base):
    __tablename__ = "insight_feedback"

    insight_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("insights.id", ondelete="CASCADE"), primary_key=True)
    customer_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("customers.id"), nullable=False, index=True)
    detector: Mapped[str] = mapped_column(String(32), nullable=False)
    useful: Mapped[bool] = mapped_column(Boolean, nullable=False)
