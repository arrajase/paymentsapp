"""The deals merchant catalogue and its discount maker-checker (plan M12), through the admin API."""

import uuid
from collections.abc import AsyncIterator

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from test_plugins import headers_for

from paymentsapp.db.session import get_session
from paymentsapp.main import create_app
from paymentsapp.modules.admin.service import AdminRole
from paymentsapp.modules.deals import catalogue
from paymentsapp.modules.deals.models import Merchant, MerchantDiscount, MerchantItem


@pytest.fixture
async def client(session: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app()

    async def test_session() -> AsyncIterator[AsyncSession]:
        yield session

    app.dependency_overrides[get_session] = test_session
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as http:
        yield http


async def test_demo_catalogue_loads_once(session: AsyncSession) -> None:
    merchants = catalogue.load_demo_merchants()
    first = await catalogue.load_into_catalogue(session, merchants)
    await session.commit()
    assert first == {"merchants": 12, "items": 36, "discounts": 5}
    again = await catalogue.load_into_catalogue(session, merchants)
    await session.commit()
    assert again == {"merchants": 0, "items": 0, "discounts": 0}
    assert await session.scalar(select(func.count()).select_from(MerchantItem)) == 36

    sweet = await session.scalar(select(Merchant).where(Merchant.upi_id == "sweetcrumbs@okmockbank"))
    assert sweet is not None and sweet.area == "Koramangala"
    discount = await catalogue.current_discount(session, sweet.id)
    assert discount is not None and discount.percent == 10


async def test_a_discount_needs_a_second_admin(client: httpx.AsyncClient, session: AsyncSession) -> None:
    await catalogue.load_into_catalogue(session, catalogue.load_demo_merchants())
    await session.commit()
    maker = await headers_for(client, session, "ops@paymentsapp.com", AdminRole.OPERATIONS)
    checker = await headers_for(client, session, "compliance@paymentsapp.com", AdminRole.COMPLIANCE)

    listed = (await client.get("/admin/v1/merchants", headers=maker)).json()
    cake_studio = next(m for m in listed if m["name"] == "Cake Studio")
    assert cake_studio["upi_id"] == "cakestudio@okmockbank" and cake_studio["discounts"] == []

    proposal = {"percent": 12, "days": 14, "reason": "weekend dessert promotion"}
    created = await client.post(f"/admin/v1/merchants/{cake_studio['id']}/discounts", json=proposal, headers=maker)
    assert created.status_code == 201 and created.json()["status"] == "pending" and not created.json()["live"]
    discount_id = created.json()["id"]
    merchant_id = cake_studio["id"]
    assert await catalogue.current_discount(session, uuid.UUID(merchant_id)) is None  # not live while pending

    own = await client.post(f"/admin/v1/discounts/{discount_id}/approve", json={}, headers=maker)
    assert own.status_code == 403  # an operations admin can't approve at all

    approved = await client.post(f"/admin/v1/discounts/{discount_id}/approve", json={}, headers=checker)
    assert approved.status_code == 200 and approved.json()["live"] is True
    live = await catalogue.current_discount(session, uuid.UUID(merchant_id))
    assert live is not None and live.percent == 12

    too_big = await client.post(
        f"/admin/v1/merchants/{merchant_id}/discounts", json={**proposal, "percent": 80}, headers=maker
    )
    assert too_big.status_code == 422

    withdrawn = await client.post(f"/admin/v1/discounts/{discount_id}/withdraw", headers=maker)
    assert withdrawn.status_code == 200 and withdrawn.json()["live"] is False
    assert await catalogue.current_discount(session, uuid.UUID(merchant_id)) is None


async def test_a_proposer_cannot_decide_their_own_discount(client: httpx.AsyncClient, session: AsyncSession) -> None:
    await catalogue.load_into_catalogue(session, catalogue.load_demo_merchants())
    await session.commit()
    both = await headers_for(
        client, session, "both@paymentsapp.com", AdminRole.PLATFORM_ADMIN, AdminRole.SECURITY_APPROVER
    )
    merchant = await session.scalar(select(Merchant).where(Merchant.upi_id == "greenbowl@okmockbank"))
    assert merchant is not None
    created = await client.post(
        f"/admin/v1/merchants/{merchant.id}/discounts",
        json={"percent": 5, "days": 7, "reason": "testing two people"},
        headers=both,
    )
    refused = await client.post(f"/admin/v1/discounts/{created.json()['id']}/approve", json={}, headers=both)
    assert refused.status_code == 403 and refused.json()["error"]["code"] == "SAME_ADMIN"
    still = await session.get(MerchantDiscount, uuid.UUID(created.json()["id"]))
    assert still is not None and still.status == "pending"
