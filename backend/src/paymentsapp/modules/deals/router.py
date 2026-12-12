"""Customer API: the deals assistant (plan M12). Turned on and off with the personalised_offers consent
(POST or DELETE /v1/consents/personalised_offers)."""

from fastapi import APIRouter, status

from paymentsapp.api.deps import CurrentCustomer, DbSession
from paymentsapp.core.errors import AppError
from paymentsapp.modules.consent import service as consent
from paymentsapp.modules.controls.service import get_value
from paymentsapp.modules.deals import assistant
from paymentsapp.modules.deals.catalogue import locations
from paymentsapp.modules.deals.models import DealMessage
from paymentsapp.modules.deals.schemas import (
    ChatIn,
    DealsOut,
    LocationIn,
    LocationOut,
    MessageOut,
    NoticeOut,
    OptionOut,
)

router = APIRouter(prefix="/v1/deals", tags=["customer"])


def _message(message: DealMessage) -> MessageOut:
    written_by = None
    if message.role == "assistant":
        written_by = "template" if (message.written_by or "template") == "template" else "ai"
    return MessageOut(
        id=message.id,
        role="assistant" if message.role == "assistant" else "customer",
        text=assistant.message_text(message),
        options=[OptionOut.model_validate(o) for o in message.options or []],
        written_by=written_by,
        created_at=message.created_at,
    )


@router.get("", response_model=DealsOut)
async def deals(customer: CurrentCustomer, session: DbSession) -> DealsOut:
    """Whether the assistant is on for this customer, where they want offers for, and the recent chat."""
    customer_id = customer.customer.id
    if not await get_value(session, "ai_deals"):
        raise AppError("FEATURE_OFF", "the deals assistant is paused; please try again later", status_code=503)
    notice = consent.notices()[consent.PERSONALISED_OFFERS]
    enabled = await consent.is_granted(session, customer_id, consent.PERSONALISED_OFFERS)
    where = await assistant.get_location(session, customer_id) if enabled else None
    messages = await assistant.history(session, customer_id) if enabled else []
    return DealsOut(
        enabled=enabled,
        notice=NoticeOut(purpose=notice.purpose, version=notice.version, title=notice.title, summary=notice.summary),
        locations=locations(),
        location=LocationOut(city=where.city, area=where.area) if where else None,
        messages=[_message(m) for m in messages],
    )


@router.put("/location", response_model=LocationOut)
async def set_location(body: LocationIn, customer: CurrentCustomer, session: DbSession) -> LocationOut:
    row = await assistant.set_location(session, customer.customer.id, customer.actor, body.city, body.area)
    return LocationOut(city=row.city, area=row.area)


@router.post("/chat", response_model=MessageOut)
async def chat(body: ChatIn, customer: CurrentCustomer, session: DbSession) -> MessageOut:
    """Ask for something ("I'm craving cakes"); the reply comes with up to three options to pay for."""
    reply = await assistant.chat(session, customer.customer.id, customer.actor, body.text.strip())
    return _message(reply.message)


@router.delete("/chat", status_code=status.HTTP_204_NO_CONTENT)
async def clear_chat(customer: CurrentCustomer, session: DbSession) -> None:
    await assistant.clear(session, customer.customer.id, customer.actor)
