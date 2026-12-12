"""AI spend insights end to end (plan M9, M10, M11) through the customer API, with an in-memory bank and a fake AI
model that records everything it is sent."""

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from test_onboarding import Phone, set_control
from test_payments_out import SHOP, Bank, funded, pay
from test_upi_linking import MINE, WEBHOOK_SECRET
from test_wallet import ESCROW

from paymentsapp.api.v1 import webhooks
from paymentsapp.core.config import get_settings
from paymentsapp.db.session import get_session
from paymentsapp.integrations.bank_gateway import BankTransaction, ConsentStatus, Direction, StatementPage, TxnStatus
from paymentsapp.integrations.devmessages import provider as dev_provider
from paymentsapp.integrations.mockbank.client import MockBankClient
from paymentsapp.main import create_app
from paymentsapp.modules.compliance.limits import IST
from paymentsapp.modules.insights import service as insights_service
from paymentsapp.modules.insights.models import Insight, InsightRun
from paymentsapp.modules.payments import service as payments_service
from paymentsapp.modules.plugins.models import PluginSetting
from paymentsapp.modules.plugins.service import seed_plugins
from paymentsapp.modules.statements import service as statements_service
from paymentsapp.modules.statements.models import MerchantCategory, SpendTransaction, StatementConsent
from paymentsapp.modules.upi import service as upi_service

CAFE = "cornerbrew@okmockbank"


class StatementBank(Bank):
    """Adds the customer's own account statement, readable only under their STATEMENT consent."""

    def __init__(self) -> None:
        super().__init__()
        self.customer_lines: list[BankTransaction] = []
        self.statement_reads: list[str | None] = []

    def customer_line(self, direction: Direction, rupees: int, counterparty: str, narration: str) -> None:
        self.customer_lines.append(
            BankTransaction(
                transaction_id=f"txn_{uuid.uuid4().hex[:12]}",
                status=TxnStatus.SUCCESS,
                failure_reason=None,
                direction=direction,
                amount_paise=rupees * 100,
                currency="INR",
                upi_id=MINE,
                counterparty_upi_id=counterparty,
                client_reference=None,
                narration=narration,
                balance_after_paise=None,
                created_at=datetime.now(UTC),
                tran_date=datetime.now(IST).date(),
                tran_type="test",
            )
        )

    async def fetch_statement(self, upi_id: str, **kwargs: Any) -> StatementPage:
        if upi_id == MINE:
            self.statement_reads.append(kwargs.get("consent_id"))
            return StatementPage(list(self.customer_lines), None)
        return await super().fetch_statement(upi_id, **kwargs)


class FakeModel:
    """Categorises anything with 'brew' as eating out, and writes cards by copying the first two facts."""

    model = "fake-model"

    def __init__(self) -> None:
        self.calls: list[dict[str, str]] = []
        self.fail_numbers = False

    async def complete_json(self, *, system: str, user: str, schema: dict[str, Any], name: str) -> dict[str, Any]:
        import json

        self.calls.append({"name": name, "user": user})
        data = json.loads(user)
        if name == "merchant_categories":
            return {
                "items": [
                    {"id": m["id"], "category": "dining" if "brew" in m["merchant"] else "other"}
                    for m in data["merchants"]
                ]
            }
        cards = []
        for f in data["findings"]:
            values = list(f["facts"].values())
            body = "You spent ₹99,999." if self.fail_numbers else f"{values[0]}: {values[1]}."
            cards.append({"id": f["id"], "title": f"About {values[0]}"[:40], "body": body})
        return {"cards": cards}

    async def check(self) -> None:
        return None


@pytest.fixture
async def client(session: AsyncSession, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[httpx.AsyncClient]:
    async def no_emulator(to: str, text: str) -> bool:
        return False

    monkeypatch.setattr(dev_provider, "push_sms_to_emulator", no_emulator)
    monkeypatch.setattr(get_settings(), "otp_resend_cooldown_seconds", 0)
    await seed_plugins(session)
    setting = await session.get(PluginSetting, "mockbank")
    assert setting is not None
    setting.config = {**setting.config, "escrow_upi_id": ESCROW}
    await session.commit()

    app = create_app()

    async def test_session() -> AsyncIterator[AsyncSession]:
        yield session

    app.dependency_overrides[get_session] = test_session
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as http:
        yield http


@pytest.fixture
def model() -> FakeModel:
    return FakeModel()


@pytest.fixture
async def bank(monkeypatch: pytest.MonkeyPatch, model: FakeModel) -> AsyncIterator[StatementBank]:
    fake = StatementBank()

    async def provider(_: AsyncSession) -> StatementBank:
        return fake

    async def llm(_: AsyncSession) -> FakeModel:
        return model

    real = MockBankClient("https://bank.test", "mbk_test", webhook_secret=WEBHOOK_SECRET)

    async def event_source(_: AsyncSession) -> MockBankClient:
        return real

    for module in (upi_service, payments_service, statements_service):
        monkeypatch.setattr(module, "get_payment_provider", provider)
    monkeypatch.setattr(statements_service, "get_aa", provider)
    monkeypatch.setattr(statements_service, "get_llm", llm)
    monkeypatch.setattr(insights_service, "get_llm", llm)
    monkeypatch.setattr(webhooks, "get_bank_event_source", event_source)
    yield fake
    await real.aclose()


async def turn_on(client: httpx.AsyncClient, phone: Phone) -> None:
    view = (await client.get("/v1/insights", headers=phone.auth)).json()
    response = await client.post(
        "/v1/consents/ai_insights", json={"notice_version": view["notice"]["version"]}, headers=phone.auth
    )
    assert response.status_code in (200, 201, 204), response.text


async def view(client: httpx.AsyncClient, phone: Phone) -> dict[str, Any]:
    response = await client.get("/v1/insights", headers=phone.auth)
    assert response.status_code == 200, response.text
    return dict(response.json())


# ---- Tests -----------------------------------------------------------------------------------------------------


async def test_nothing_happens_without_consent(
    client: httpx.AsyncClient, session: AsyncSession, bank: StatementBank, model: FakeModel
) -> None:
    phone = await funded(client, session, bank)
    off = await view(client, phone)
    assert off["enabled"] is False and off["cards"] == [] and off["summary"] is None
    assert off["notice"]["purpose"] == "ai_insights"
    refused = await client.post("/v1/insights/refresh", headers=phone.auth)
    assert refused.status_code == 403 and refused.json()["error"]["code"] == "CONSENT_REQUIRED"
    assert await session.scalar(select(func.count()).select_from(SpendTransaction)) == 0
    assert model.calls == []

    await set_control(session, "ai_insights", False)
    paused = await client.get("/v1/insights", headers=phone.auth)
    assert paused.status_code == 503


async def test_wallet_insights(
    client: httpx.AsyncClient, session: AsyncSession, bank: StatementBank, model: FakeModel
) -> None:
    phone = await funded(client, session, bank)  # ₹500 added
    await pay(client, phone, {"kind": "merchant", "amount": 20_000, "payee_upi_id": SHOP})
    await turn_on(client, phone)

    shown = await view(client, phone)
    assert shown["enabled"] is True and shown["cards"]
    categories = {c["category"]: c["amount"] for c in shown["summary"]["categories"]}
    assert categories == {"shopping": 20_000}  # "shop" matches a rule; adding money isn't spending
    card = shown["cards"][0]
    assert card["written_by"] == "ai" and card["facts"]
    run = await session.scalar(select(InsightRun))
    assert run is not None and run.trigger == "first"


async def test_bank_statement_under_consent(
    client: httpx.AsyncClient, session: AsyncSession, bank: StatementBank, model: FakeModel
) -> None:
    phone = await funded(client, session, bank)
    await turn_on(client, phone)
    bank.customer_line(Direction.DEBIT, 350, CAFE, "UPI to cornerbrew ravi 9876543210")
    bank.customer_line(Direction.CREDIT, 50_000, "employer@okmockbank", "Salary")
    bank.customer_line(Direction.DEBIT, 500, ESCROW, "Add money to wallet")  # the wallet top-up, already counted

    started = await client.post("/v1/insights/bank", headers=phone.auth)
    assert started.status_code == 201 and started.json()["status"] == "pending"
    assert (await view(client, phone))["bank"]["status"] == "pending"
    assert bank.statement_reads == []  # nothing read before the customer approves

    bank.set_status(MINE, ConsentStatus.ACTIVE)
    shown = await view(client, phone)
    assert shown["bank"]["status"] == "active" and bank.statement_reads
    sources = (await session.execute(select(SpendTransaction.source, SpendTransaction.category))).all()
    assert ("bank", "dining") in sources and ("bank", "income") in sources
    assert len([s for s in sources if s[0] == "bank"]) == 2  # the escrow line was skipped
    assert await session.scalar(select(func.count()).select_from(MerchantCategory)) == 1  # remembered

    # The model never saw a UPI ID, a phone number or an amount for categorising.
    for call in model.calls:
        assert "@" not in call["user"] and "9876543210" not in call["user"]
    categorising = [c for c in model.calls if c["name"] == "merchant_categories"]
    assert categorising and "350" not in categorising[0]["user"]

    stopped = await client.delete("/v1/insights/bank", headers=phone.auth)
    assert stopped.status_code == 204
    assert await session.scalar(select(func.count()).where(SpendTransaction.source == "bank")) == 0


async def test_a_disliked_card_stays_hidden(
    client: httpx.AsyncClient, session: AsyncSession, bank: StatementBank, model: FakeModel
) -> None:
    phone = await funded(client, session, bank)
    await pay(client, phone, {"kind": "merchant", "amount": 20_000, "payee_upi_id": SHOP})
    await turn_on(client, phone)
    first = (await view(client, phone))["cards"][0]
    response = await client.post(f"/v1/insights/{first['id']}/feedback", json={"useful": False}, headers=phone.auth)
    assert response.status_code == 204
    refreshed = (await client.post("/v1/insights/refresh", headers=phone.auth)).json()
    assert first["detector"] not in [c["detector"] for c in refreshed["cards"]] or all(
        c["facts"] != first["facts"] for c in refreshed["cards"]
    )


async def test_failing_cards_use_templates_and_refreshes_are_limited(
    client: httpx.AsyncClient, session: AsyncSession, bank: StatementBank, model: FakeModel
) -> None:
    phone = await funded(client, session, bank)
    await pay(client, phone, {"kind": "merchant", "amount": 20_000, "payee_upi_id": SHOP})
    model.fail_numbers = True
    await turn_on(client, phone)
    cards = (await view(client, phone))["cards"]
    assert cards and all(c["written_by"] == "template" for c in cards)
    assert "99,999" not in str(cards)

    for _ in range(3):
        assert (await client.post("/v1/insights/refresh", headers=phone.auth)).status_code == 200
    limited = await client.post("/v1/insights/refresh", headers=phone.auth)
    assert limited.status_code == 429


async def test_turning_insights_off_deletes_their_data(
    client: httpx.AsyncClient, session: AsyncSession, bank: StatementBank, model: FakeModel
) -> None:
    phone = await funded(client, session, bank)
    await turn_on(client, phone)
    bank.customer_line(Direction.DEBIT, 350, CAFE, "coffee")
    await client.post("/v1/insights/bank", headers=phone.auth)
    bank.set_status(MINE, ConsentStatus.ACTIVE)
    await view(client, phone)
    assert await session.scalar(select(func.count()).select_from(SpendTransaction))

    off = await client.delete("/v1/consents/ai_insights", headers=phone.auth)
    assert off.status_code == 204, off.text
    for table in (SpendTransaction, Insight, InsightRun):
        assert await session.scalar(select(func.count()).select_from(table)) == 0, table.__tablename__
    consent = await session.scalar(select(StatementConsent))
    assert consent is not None and consent.status == "ended" and consent.end_reason == "insights_off"
    assert (await view(client, phone))["enabled"] is False
