from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict


class FactOut(BaseModel):
    label: str
    value: str


class CardOut(BaseModel):
    id: UUID
    detector: str
    title: str
    body: str
    facts: list[FactOut]  # "How was this calculated?"
    written_by: Literal["ai", "template"]
    created_at: datetime


class CategoryOut(BaseModel):
    category: str
    label: str
    amount: int  # paise
    share: int  # percent of this month's spending


class SummaryOut(BaseModel):
    month: str
    spend_this_month: int
    spend_same_days_last_month: int
    categories: list[CategoryOut]


class NoticeOut(BaseModel):
    purpose: str
    version: str
    title: str
    summary: str


class BankOut(BaseModel):
    status: Literal["none", "pending", "active"]
    upi_id_masked: str | None
    approve_at: str | None  # where to approve a pending request


class InsightsOut(BaseModel):
    enabled: bool  # the customer has turned AI spend insights on
    notice: NoticeOut  # what turning them on means (Privacy and consents)
    bank: BankOut
    last_updated: datetime | None
    summary: SummaryOut | None
    cards: list[CardOut]


class FeedbackIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    useful: bool
