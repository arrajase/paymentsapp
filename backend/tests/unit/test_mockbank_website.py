"""Creating demo merchants through the mock bank's website API, against a fake bank (httpx.MockTransport)."""

import json

import httpx

from paymentsapp.integrations.mockbank.website import DemoCustomer, MockBankWebsite
from paymentsapp.modules.deals.catalogue import load_demo_merchants

BANK = "https://bank.test"
WHO = DemoCustomer("sweetcrumbs", "Sweet", "Crumbs Bakery", "7000000101", "sweetcrumbs")


class FakeWebsite:
    def __init__(self, *, exists: bool = False) -> None:
        self.customers: dict[str, str] = {"sweetcrumbs": "pw"} if exists else {}
        self.accounts: list[dict[str, str]] = [{"account_id": "acc1", "currency": "INR"}] if exists else []
        self.upis: list[str] = ["sweetcrumbs@okmockbank"] if exists else []
        self.requests: list[httpx.Request] = []
        self.taken_mobiles: set[str] = set()
        self.mobiles_used: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path, body = request.url.path, json.loads(request.content or b"{}")
        if request.method == "POST" and request.headers.get("origin") != BANK:
            return httpx.Response(403, json={"error": {"code": "ORIGIN_NOT_ALLOWED"}})
        if path == "/auth/signup":
            if body["login_id"] in self.customers:
                return httpx.Response(409, json={"error": {"code": "CONFLICT", "message": "login id already taken"}})
            if body["mobile_number"] in self.taken_mobiles:
                message = "mobile number is already registered"
                return httpx.Response(409, json={"error": {"code": "CONFLICT", "message": message}})
            self.mobiles_used.append(body["mobile_number"])
            self.customers[body["login_id"]] = body["password"]
            return httpx.Response(200, json={"customer_id": "c1"})
        if path == "/auth/login":
            ok = self.customers.get(body["login_id"]) == body["password"]
            return httpx.Response(200, headers={"set-cookie": "session=s1; Path=/"}) if ok else httpx.Response(401)
        if path == "/upi" and request.method == "GET":
            return httpx.Response(200, json=[{"upi_id": u} for u in self.upis])
        if path == "/accounts" and request.method == "GET":
            return httpx.Response(200, json=self.accounts)
        if path == "/accounts":
            assert body["currency"] == "INR"
            self.accounts.append({"account_id": "acc1", "currency": "INR"})
            return httpx.Response(200, json=self.accounts[-1])
        if path == "/upi":
            assert body["handle"].isalnum() and body["upi_pin"].isdigit() and len(body["upi_pin"]) == 6
            self.upis.append(f"{body['handle']}@okmockbank")
            return httpx.Response(200, json={"upi_id": self.upis[-1]})
        return httpx.Response(404)


async def test_creates_a_merchant_with_account_and_upi_id() -> None:
    bank = FakeWebsite()
    site = MockBankWebsite(BANK, transport=httpx.MockTransport(bank))
    upi_id, created = await site.ensure_merchant(WHO, "pw")
    await site.aclose()
    assert (upi_id, created) == ("sweetcrumbs@okmockbank", True)
    assert [f"{r.method} {r.url.path}" for r in bank.requests] == [
        "POST /auth/signup",
        "POST /auth/login",
        "GET /upi",
        "GET /accounts",
        "POST /accounts",
        "POST /upi",
    ]


async def test_an_existing_merchant_is_left_alone() -> None:
    bank = FakeWebsite(exists=True)
    site = MockBankWebsite(BANK, transport=httpx.MockTransport(bank))
    upi_id, created = await site.ensure_merchant(WHO, "pw")
    await site.aclose()
    assert (upi_id, created) == ("sweetcrumbs@okmockbank", False)
    assert not [r for r in bank.requests if r.url.path in ("/accounts", "/upi") and r.method == "POST"]


def test_demo_merchants_file_is_valid() -> None:
    merchants = load_demo_merchants()
    assert len({m.handle for m in merchants}) == len(merchants) == 12
    assert len({m.mobile for m in merchants}) == len(merchants)
    assert all(m.items and all(price > 0 for _, price, _ in m.items) for m in merchants)
    assert any("cake" in tags for m in merchants for _, _, tags in m.items)


async def test_a_mobile_number_someone_else_has_is_replaced() -> None:
    bank = FakeWebsite()
    bank.taken_mobiles = {"7000000101", "7901000101"}
    site = MockBankWebsite(BANK, transport=httpx.MockTransport(bank))
    upi_id, created = await site.ensure_merchant(WHO, "pw")
    await site.aclose()
    assert (upi_id, created) == ("sweetcrumbs@okmockbank", True)
    assert bank.mobiles_used == ["7902000101"]
