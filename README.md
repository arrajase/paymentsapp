# paymentsapp

A wallet app for customers in India (React Native mobile app), an admin website for internal staff (Next.js), and
one FastAPI backend. Development and demos run against the mock bank,
[mockbankforpayments](https://github.com/arrajase/mockbankforpayments), which also holds the wallet's escrow
account.

- [PROJECT_PLAN.md](PROJECT_PLAN.md): the design, modules, security and regulatory checks, and roadmap.
- [build-and-compliance-roadmap.md](build-and-compliance-roadmap.md): the parallel build and regulatory tracks.
- [docs/integrations/mockbank-api.md](docs/integrations/mockbank-api.md): how the backend uses the mock bank.
- [How it works](#how-it-works): flow diagrams for sign-in, UPI linking, payments, insights, deals and admin approvals.

## Quick start

After the one-time setup below (backend `.env`, database, admin accounts), start everything with:

```
.\dev.cmd                       # phone with Expo Go on the same Wi-Fi (default)
.\dev.cmd -Device emulator      # Android emulator instead (start it first)
.\dev.cmd -Skip worker,admin    # leave some parts out
```

It first opens the hosted mock bank's website in your browser, so the bank (which sleeps when idle) wakes up while
the rest starts; that page is also where test customers approve requests with their UPI PIN (`-Skip bank` to leave
it out). Then it opens one Windows Terminal window with a tab each for the backend, the worker, the admin website and
Expo, and points the mobile app at this PC (`mobile/.env.local`). Scan the QR code in the Expo tab with Expo Go. Sign-in codes
are in the admin website's Dev inbox (http://localhost:3000). Close the window to stop everything. `.\dev.cmd -DryRun`
shows what it would start.

## Backend

Needs [uv](https://docs.astral.sh/uv/). uv installs Python 3.12 itself.

```
cd backend
uv sync                                   # install dependencies from uv.lock
cp .env.example .env                      # then fill in values; .env is never committed
uv run uvicorn paymentsapp.main:app --port 8001 --reload
```

The API runs on port 8001, so it doesn't clash with a local mock bank on port 8000. Interactive docs are at
http://localhost:8001/docs (development only).

To reach the backend from a phone on the same Wi-Fi, add `--host 0.0.0.0` and set `EXPO_PUBLIC_API_URL` in
`mobile/.env.local` to `http://<this PC's IP>:8001`.

The worker runs next to the API, in its own terminal. It picks up bank events the webhook missed (the hosted mock
bank can't reach a laptop):

```
uv run python -m paymentsapp.worker
```

### Database

Postgres on Neon. Put `DATABASE_URL` and `TEST_DATABASE_URL` in `backend/.env`, pasted as Neon shows them (direct,
not pooled). The backend uses the asyncpg driver and always verifies TLS.

```
uv run alembic upgrade head                          # apply migrations to DATABASE_URL
uv run alembic revision --autogenerate -m "what"     # new migration after changing models; review it before use
```

Each module's tables live in its own `models.py`; add the module to `src/paymentsapp/db/models.py` so Alembic sees
it.

### Admin accounts

Admins sign in to the admin website with a login ID (a name or an email address), password and a code from an authenticator app (TOTP). Create one
with:

```
uv run python -m paymentsapp.cli create-admin --login-id you@paymentsapp.com --name "Your Name" --roles platform_admin
uv run python -m paymentsapp.cli list-admins
```

It asks for the password and prints the TOTP secret once. Roles: `viewer`, `platform_admin` (proposes plugin and
control changes), `security_approver` (approves them), `operations`, `compliance`, `support`. A change needs two
different admins, so create at least one `platform_admin` and one `security_approver`.

### Checks

```
uv run pytest                 # unit tests, plus integration tests if TEST_DATABASE_URL is set
uv run pytest -m contract     # contract tests against the real mock bank (needs MOCKBANK_* in .env)
uv run ruff check src tests
uv run ruff format src tests
uv run mypy src
```

CI runs the same checks plus a dependency vulnerability scan (`.github/workflows/backend.yml`).

## Admin website

Needs Node.js 20 or later. Start the backend first (port 8001), then:

```
cd admin-web
npm install
cp .env.example .env.local        # ADMIN_API_BASE_URL=http://localhost:8001
npm run dev                       # http://localhost:3000
```

Sign in with an admin account (see *Admin accounts* above) and the code from your authenticator app. Pages:
**Plugins** (settings, secrets shown as previews, propose a change, health with a **Check now** button), **Controls** (security controls and feature
switches, within the limits in `config/security_controls.yaml` and `config/features.yaml`), **Approvals** (approve,
reject or withdraw) and **Audit log**. A change takes effect only after a different admin with the `security_approver` role approves it.

The first time, import the mock bank values from `backend/.env` into the plugin registry:

```
cd backend
uv run python -m paymentsapp.cli seed-plugins
```

After that, change them on the admin website rather than in `.env`.

## Mobile app

Expo (React Native), running in Expo Go on the Android emulator. Start the backend first (port 8001), then:

```
cd mobile
npm install
cp .env.example .env.local        # EXPO_PUBLIC_API_URL=http://10.0.2.2:8001 (the emulator's name for this PC)
npx expo start --android          # installs Expo Go on the emulator the first time, then opens the app
```

Sign up with a test number such as `+91 90000 00001`. The code arrives as an SMS in the emulator (when `adb` is on
PATH or `ADB_PATH` is set in `backend/.env`) and on the admin website's **Dev inbox**. To try fingerprint unlock, add
a fingerprint in the emulator's Android settings, switch it on in the app, then touch the sensor from the emulator's
extended controls (or run `adb -e emu finger touch 1`).

Checks: `npm run typecheck` and `npm run lint`.

## Deploying to Render (demo)

`render.yaml` describes two free Render web services: **paymentsapp-api** (the backend, with the worker running
inside it, as Render's free tier has no background workers) and **paymentsapp-admin** (the admin website). The
mobile app is published with **EAS Update**, so Expo Go on any phone opens it without this PC running.

This is a demo deployment: `ENVIRONMENT=development` keeps the Dev inbox (sign-in codes are read on the admin
website) and password-only admin sign-in, on a public address. Use mock money and test identities only.

1. Commit and push to GitHub.
2. **Neon:** create a branch (for example `render`) from the database the laptop uses, and copy its connection
   string. The branch is a copy of today's data, and from then on the laptop and Render don't affect each other.
3. **Render:** New > Blueprint > this repository. When asked, paste:
   - `DATABASE_URL`: the branch's connection string;
   - `FIELD_ENCRYPTION_KEYS` and `BLIND_INDEX_KEY`: the same values as in `backend/.env` (the copied data is
     encrypted with them);
   - `ADMIN_API_BASE_URL`: leave it for now (Render may ask; put any `https://` address and fix it in step 5).
4. Wait for the first deploy, then open `https://<api>.onrender.com/health`.
5. On **paymentsapp-admin** > Environment, set `ADMIN_API_BASE_URL` to the API's address
   (`https://<api>.onrender.com`) and save; it redeploys.
6. **Mock bank:** on its Developer page, set the app's webhook URL to
   `https://<api>.onrender.com/v1/webhooks/mockbank`.
7. **Mobile app** (once): create a free account at expo.dev, then in `mobile/` run `npx eas-cli login`,
   `npx eas-cli init` and `npx eas-cli update:configure` (keep `runtimeVersion` as `{"policy": "sdkVersion"}`, which
   Expo Go needs). Then publish from the repo root:

   ```
   .\publish-app.cmd -ApiUrl https://<api>.onrender.com
   ```

   On the phone, sign in to Expo Go with the same Expo account and open **paymentsapp**. After any change to the app,
   run `.\publish-app.cmd` again (it remembers the address in `mobile/.env.render`).

To change an admin's password on the deployment, run from `backend/` with `DATABASE_URL` set to the branch:
`uv run python -m paymentsapp.cli reset-admin-password --login-id <login>`.

Free services sleep after 15 minutes without traffic; the first request then takes about a minute (the mock bank
sleeps too). While the API sleeps the worker is paused, and missed bank events are caught up when it wakes.

## Status

Phase 0 (foundations) is in progress. Done: backend skeleton, logging with PII redaction, the error format, the
mock bank adapter, the reviewed config files, the database layer with migrations, the hash-chained audit log, field
encryption, admin sign-in with roles, the plugin registry with maker-checker approvals, and the admin website
(sign-in, plugins, controls, approvals, audit log, Dev inbox), and runtime controls with `GET /v1/app-config` for the
mobile app.

Phase 1 (customer onboarding) backend is done: sign-up and sign-in by OTP, device registration with an app PIN,
device-signed returning sign-in, rotating refresh tokens, a second identifier, slim KYC (T0, T1, mock T2) and consents.
Try it from http://localhost:8001/docs: request a code, read it on the admin website's **Dev inbox**, then verify it.
The mobile app covers the same flows on the Android emulator.

Phase 2 (UPI linking) is built: step-up confirmation with the app PIN and device key, finding the customer's UPI ID
by their verified mobile at the mock bank, the KYC name match, a `LINK` consent approved with the UPI PIN on the mock
bank website, set default, unlink, and the signed bank webhook. To try it in the app, complete minimum KYC with the
same name as the mock bank account (for the test customer `test1`, **Test User**), open **Bank accounts (UPI)**, link
the UPI ID found for your mobile, then approve the request under **App Permissions** on the mock bank website and
tap **I've approved it**. The worker polls the bank's event feed for missed webhooks, the
admin website shows each plugin's health, and the contract tests run nightly in CI
(`.github/workflows/mockbank-contract.yml`, which needs the `MOCKBANK_*` repository secrets). Refusing to disable a
plugin that holds money arrives with the ledger in Phase 3.

Phase 3 (wallet and payments) is built. In the app's **Wallet**:
- **Add money** from your linked UPI ID; approve it under **Pending Requests** on the mock bank website with the UPI
  PIN.
- **Pay a UPI ID**, for example a merchant created as an ordinary customer on the mock bank website.
- **Send to a wallet** (another app customer, by mobile number) and **Withdraw to bank**: both need full KYC, and
  for sending, the recipient needs full KYC too.

Spend insights (AI) are in the app under **Spend insights**: turn them on, optionally include the linked bank
account (approved under **App Permissions** on the mock bank website), and see this month's spending by category
with short cards about what changed. The figures are computed by the backend; an AI model only words them. Without a
model the cards use template text. To use OpenAI, open **Plugins > openai** on the admin website, propose your model
name (for example `gpt-4.1-mini`), the API key and **enabled**, and have the second admin approve it. Rules and
thresholds are in `config/insights.yaml`; see `docs/compliance/ai-governance.md` for what the model may see.

The deals assistant is in the app under **Deals assistant**: turn on personalised offers, pick a city and area, and
ask in your own words ("I'm craving cakes", "dinner under ₹300", "something cheaper"). It suggests up to three items
from the demo merchants in `config/demo_merchants.yaml`, or a place you already pay often, that fit your wallet
balance and usual spending. Shops can't pay to rank higher, and if you've spent more than usual this month it says so; **Pay**
opens the normal Pay screen with the shop's UPI ID and price filled in. Load the merchants once with
`uv run python -m paymentsapp.cli seed-demo-merchants` from `backend/` (it creates them at the mock bank too; set `DEMO_MERCHANT_PASSWORD` first).
Merchant discounts are proposed and approved on the admin website's **Merchants** page. Chat limits and locations
are in `config/deals.yaml`.

Payments out are confirmed with the app PIN. Limits by KYC tier are in `config/compliance_limits.yaml`. The admin
website's **Reconciliation** page shows the ledger totals and compares the escrow account with the bank. The bank's
escrow balance must equal the ledger's for a clean run, so money put into escrow outside the app (for example a test
deposit on the mock bank website) shows up as an issue.

Integration tests wipe and rebuild the `*_test` database on every run. CI has no database, so it runs unit tests
only.

## How it works

Diagrams of the main flows. GitHub draws them; in VS Code, install a Mermaid preview extension. Amounts move in the
app's own double-entry ledger; the mock bank holds the real (mock) money in the escrow account.

### The parts

```mermaid
flowchart LR
    phone["Mobile app<br/>(Expo, React Native)"]
    admin["Admin website<br/>(Next.js)"]
    subgraph backend["Backend (FastAPI)"]
        api["API"]
        worker["Worker<br/>(bank events, settling, reconciliation, nightly insights)"]
    end
    db[("Postgres (Neon)<br/>ledger, payments, audit log")]
    bank["MockBank<br/>customer accounts, UPI IDs,<br/>wallet escrow account"]
    ai["OpenAI<br/>(plugin, optional)"]

    phone -->|"HTTPS, signed device"| api
    admin -->|"staff sign-in, maker-checker"| api
    api --> db
    worker --> db
    api -->|"partner API"| bank
    worker -->|"events, statements"| bank
    bank -->|"signed webhooks"| api
    api -->|"redacted data only"| ai
```

### Sign-up and sign-in

```mermaid
sequenceDiagram
    actor C as Customer
    participant App as Mobile app
    participant API as Backend
    participant Inbox as Dev inbox (admin website)

    C->>App: Enter mobile number
    App->>API: POST /v1/auth/otp
    API->>Inbox: One-time code (stands in for SMS)
    C->>App: Enter the code
    App->>API: Verify code
    App->>App: Create a device key pair (private key stays on the phone)
    C->>App: Choose an app PIN
    App->>API: Enrol device: public key + app PIN
    API-->>App: Access and refresh tokens

    Note over App,API: Returning sign-in, no code needed
    App->>API: Ask for a challenge
    API-->>App: Challenge
    App->>App: Sign it with the device key (after app PIN or fingerprint)
    App->>API: Signed challenge
    API-->>App: New tokens
```

KYC tiers: **T0** after sign-up, **T1** with name and date of birth (minimum KYC), **T2** from the KYC plugin (mock,
approves at once). Limits per tier are in `config/compliance_limits.yaml`.

### Linking a UPI ID

```mermaid
sequenceDiagram
    actor C as Customer
    participant App as Mobile app
    participant API as Backend
    participant Bank as MockBank

    C->>App: Bank accounts (UPI), link
    App->>API: Step-up: sign with device key + app PIN
    API->>Bank: Find UPI IDs for the verified mobile number
    Bank-->>API: UPI ID and account holder name
    API->>API: Name must match the KYC name
    API->>Bank: Request a LINK consent
    API-->>App: Link pending
    C->>Bank: Website, App Permissions, approve with UPI PIN
    Bank-->>API: Webhook consent.updated (worker polls too)
    API->>Bank: Read the consent again (never trust the event alone)
    API->>API: Link becomes active
```

### Adding money to the wallet

```mermaid
sequenceDiagram
    actor C as Customer
    participant App as Mobile app
    participant API as Backend
    participant Bank as MockBank
    participant L as Ledger

    C->>App: Add money, amount
    App->>API: POST add money (Idempotency-Key)
    API->>API: Check KYC limits, save payment CHECKED
    API->>Bank: Collect request: customer UPI ID to escrow
    API-->>App: AWAITING_AUTH
    C->>Bank: Website, Pending Requests, approve with UPI PIN
    Bank->>Bank: Customer account to escrow account
    Bank-->>API: Webhook collect.updated
    API->>Bank: Read the collect request again
    API->>L: Debit escrow, credit customer wallet
    API->>API: Payment SUCCESS
    API-->>App: Balance updated, alert sent
```

If the bank's answer is lost the payment is `UNKNOWN`; the worker asks again until it settles. Money is credited
only from the bank's own record, and only once.

### Paying a UPI ID or withdrawing to the bank

```mermaid
sequenceDiagram
    actor C as Customer
    participant App as Mobile app
    participant API as Backend
    participant L as Ledger
    participant Bank as MockBank

    C->>App: Pay, UPI ID and amount
    App->>API: Check payee
    API->>Bank: Verify UPI ID
    API-->>App: Masked name
    C->>App: Confirm with app PIN
    App->>API: POST payment (Idempotency-Key, step-up token)
    API->>API: Check limits and balance
    API->>L: Hold: debit wallet, credit in transit
    API->>Bank: Pay from escrow to the payee
    alt Bank says SUCCESS
        API->>L: Capture: debit in transit, credit escrow
        API-->>App: Paid
    else Bank says FAILED
        API->>L: Release: money back to the wallet
        API-->>App: Did not go through
    else No answer
        API-->>App: Checking with the bank (UNKNOWN)
        Note over API,Bank: Worker retries with the same idempotency key until SUCCESS or FAILED
    end
```

A withdrawal is the same, paid to the customer's own default linked UPI ID. **Send to a wallet** (P2P) never
reaches the bank: the ledger debits one wallet and credits the other in one step (both customers need full KYC).

### Payment states

```mermaid
stateDiagram-v2
    [*] --> CREATED
    CREATED --> CHECKED: limits and balance OK
    CHECKED --> AWAITING_AUTH: add money, waiting for the UPI PIN at the bank
    CHECKED --> SUCCESS
    CHECKED --> FAILED
    CHECKED --> UNKNOWN: bank answer lost
    AWAITING_AUTH --> SUCCESS
    AWAITING_AUTH --> FAILED: rejected or expired
    UNKNOWN --> SUCCESS: worker asked again
    UNKNOWN --> FAILED
    SUCCESS --> [*]
    FAILED --> [*]
```

### Spend insights (AI)

```mermaid
flowchart TD
    consent{"AI insights consent on?"} -->|no| off["Nothing is read or stored"]
    consent -->|yes| wallet["Wallet payments<br/>(from the app's own records)"]
    consent -->|yes| stmt{"Bank statement included?<br/>(STATEMENT consent approved at the bank)"}
    stmt -->|yes| bank["Bank statement lines<br/>(wallet top-ups and withdrawals skipped)"]
    wallet --> cat["Categorise each payee<br/>rules first, then AI for unknown merchants"]
    bank --> cat
    cat --> analysis["Code computes totals, changes, unusual spends"]
    analysis --> word["AI words each finding<br/>(figures only, no names or UPI IDs)"]
    word --> check{"Every number from the figures?<br/>No banned claims?"}
    check -->|yes| card["Insight card"]
    check -->|no| tpl["Template text"]
    tpl --> card
```

Runs on the first visit, on **Refresh**, and nightly from 01:00 IST in the worker. Turning the consent off deletes
the copied data and cards.

### Deals assistant (AI agent)

```mermaid
sequenceDiagram
    actor C as Customer
    participant App as Mobile app
    participant API as Backend
    participant Agent as AI agent (OpenAI)
    participant Tools as Tools (code)

    C->>App: "I'm craving cakes"
    App->>API: POST /v1/deals/chat
    API->>API: Consent, chosen area, hourly limit
    API->>Agent: Redacted message + last few turns
    Agent->>Tools: find_food(cake)
    Tools-->>Agent: Options ranked by code: fits wallet, usual spend, shops paid before, rating, capped discount
    Agent->>Tools: my_budget() if money matters
    Tools-->>Agent: Balance and this month vs usual
    Agent->>Tools: answer(text, option ids)
    Tools->>Tools: Check: ids found this turn, numbers from tool results, no identifiers or advice
    alt Check fails
        Tools-->>Agent: Problems, fix and answer again
    end
    API->>API: Add a spending note if this month is above usual
    API->>API: Store encrypted chat, audit what was shown and why
    API-->>App: Reply + option cards
    C->>App: Pay on a card
    App->>App: Opens the normal Pay screen, prefilled (app PIN still needed)
```

Without the OpenAI plugin, or if the agent fails, a keyword reader and template replies answer instead. Turning
**Personalised offers** off deletes the chat and the saved area.

### Admin changes (maker-checker)

```mermaid
sequenceDiagram
    actor M as Admin 1 (maker)
    actor K as Admin 2 (checker)
    participant Web as Admin website
    participant API as Backend
    participant Audit as Audit log

    M->>Web: Propose a change (plugin key, control, merchant discount)
    Web->>API: Change request (secrets encrypted, never shown again)
    API->>Audit: Proposed
    K->>Web: Approvals
    Web->>API: Approve or reject
    API->>API: Same person can't approve their own change
    API->>Audit: Approved, change applied
```

### Background worker

```mermaid
flowchart LR
    tick(["Every few seconds"]) --> events["Read the bank's event feed<br/>(webhooks missed)"]
    tick --> settle["Settle payments still<br/>AWAITING_AUTH or UNKNOWN"]
    tick --> recon["Once a day: reconcile<br/>escrow at the bank vs the ledger"]
    tick --> insights["From 01:00 IST: nightly<br/>spend insights"]
    tick --> clean["Once a day: delete<br/>old deals chat"]
```

On Render the worker runs inside the API process (`RUN_WORKER_IN_API`); locally it is its own terminal tab.
