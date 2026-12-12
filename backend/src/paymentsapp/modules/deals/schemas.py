from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class NoticeOut(BaseModel):
    purpose: str
    version: str
    title: str
    summary: str


class LocationOut(BaseModel):
    city: str
    area: str


class LocationIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    city: str = Field(max_length=40)
    area: str = Field(max_length=40)


class OptionOut(BaseModel):
    kind: Literal["catalogue", "usual"] = "catalogue"  # usual: a place they pay often, outside the catalogue
    item_id: UUID | None
    item: str
    merchant: str
    upi_id: str  # pay this with the normal Pay flow
    area: str | None
    rating: float | None
    price: int  # paise, before discount
    discount_percent: int
    net_price: int  # paise, what to pay
    reasons: list[str]  # why it was suggested
    paid_before: bool
    affordable: bool  # fits the wallet balance


class MessageOut(BaseModel):
    id: UUID
    role: Literal["customer", "assistant"]
    text: str
    options: list[OptionOut]
    written_by: Literal["ai", "template"] | None
    created_at: datetime


class DealsOut(BaseModel):
    enabled: bool  # the customer has turned personalised offers on
    notice: NoticeOut
    locations: dict[str, list[str]]  # city -> areas to choose from
    location: LocationOut | None
    messages: list[MessageOut]


class ChatIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1, max_length=500)
