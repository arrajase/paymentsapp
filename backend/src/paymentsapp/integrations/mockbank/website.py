"""The mock bank's customer website API, for creating demo merchants only (plan M12 demo data).

It does what a person does on the bank's website: sign up, log in, open an INR account and create a UPI ID. It's
never used for payments; the payments app reaches the bank only through the gateway API (client.py). Every step
skips what already exists, so seeding twice changes nothing.
"""

import secrets
from dataclasses import dataclass
from typing import Any

import httpx

UPI_SUFFIX = "@okmockbank"


class WebsiteError(Exception):
    pass


@dataclass(frozen=True)
class DemoCustomer:
    login_id: str
    first_name: str
    last_name: str
    mobile: str
    handle: str


class MockBankWebsite:
    def __init__(self, base_url: str, *, transport: httpx.AsyncBaseTransport | None = None):
        origin = base_url.rstrip("/")
        # Writes must carry the bank's own Origin (its cross-site request check); the session is a cookie.
        self._http = httpx.AsyncClient(
            base_url=origin, headers={"Origin": origin}, timeout=httpx.Timeout(90.0, connect=60.0), transport=transport
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    async def _send(self, method: str, path: str, body: dict[str, Any] | None = None) -> httpx.Response:
        return await self._http.request(method, path, json=body)

    @staticmethod
    def _error_code(response: httpx.Response) -> str:
        try:
            return str(response.json()["error"]["code"])
        except (ValueError, KeyError, TypeError):
            return f"HTTP_{response.status_code}"

    async def ensure_merchant(self, who: DemoCustomer, password: str) -> tuple[str, bool]:
        """Make sure the customer, an INR account and the UPI ID exist. Returns (UPI ID, created anything)."""
        created = False
        signup = await self._send(
            "POST",
            "/auth/signup",
            {
                "first_name": who.first_name,
                "last_name": who.last_name,
                "login_id": who.login_id,
                "mobile_number": who.mobile,
                "password": password,
                "confirm_password": password,
            },
        )
        if signup.is_success:
            created = True
        elif self._error_code(signup) != "CONFLICT":
            raise WebsiteError(f"{who.login_id}: sign-up failed ({self._error_code(signup)})")

        self._http.cookies.clear()
        login = await self._send("POST", "/auth/login", {"login_id": who.login_id, "password": password})
        if not login.is_success:
            # The login ID exists but isn't ours, or was created with another password.
            raise WebsiteError(f"{who.login_id}: can't sign in ({self._error_code(login)}); is the login ID taken?")

        upi_id = f"{who.handle}{UPI_SUFFIX}"
        existing = await self._send("GET", "/upi")
        if existing.is_success and any(u.get("upi_id") == upi_id for u in existing.json()):
            return upi_id, created

        accounts = await self._send("GET", "/accounts")
        inr = [a for a in (accounts.json() if accounts.is_success else []) if a.get("currency") == "INR"]
        if inr:
            account_id = inr[0]["account_id"]
        else:
            opened = await self._send(
                "POST", "/accounts", {"account_type": "checking", "account_name": "Merchant account", "currency": "INR"}
            )
            if not opened.is_success:
                raise WebsiteError(f"{who.login_id}: couldn't open an account ({self._error_code(opened)})")
            account_id = opened.json()["account_id"]
            created = True

        # Merchants only receive money, so their UPI PIN is never needed: a random one, not kept anywhere.
        made = await self._send(
            "POST",
            "/upi",
            {"handle": who.handle, "account_id": account_id, "upi_pin": f"{secrets.randbelow(10**6):06d}"},
        )
        if not made.is_success:
            raise WebsiteError(f"{who.login_id}: couldn't create {upi_id} ({self._error_code(made)})")
        return upi_id, True
