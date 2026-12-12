# AI governance

How paymentsapp uses AI models, and the controls around them (PROJECT_PLAN.md 7.5 and 8.7, RBI FREE-AI). Update
this file in the same pull request as any change to a prompt, a model, or what data a model receives.

## Model inventory

| Component | Purpose | Model | Owner | Data the model receives | Risk |
|---|---|---|---|---|---|
| Merchant categorisation (`modules/statements/categorizer.py`, prompt `categorise-2026-11-27`) | Put a merchant nobody has categorised yet into one of the fixed spending categories | The `openai` plugin's model, chosen on the admin website | Engineering | The merchant's handle (the part of a UPI ID before `@`) and the bank's narration, both with UPI IDs, email addresses, phone numbers and long numbers removed. No amount, date or customer. | Low: a wrong category changes a spending total, never a payment. Answers outside the category list are discarded. |
| Spend insight wording (`ai/agents/spend_insights_agent.py`, prompt `insights-2026-11-27`) | Turn findings the code has already computed into a short card | The same model | Engineering | Each finding's kind and its formatted facts: category names, rupee amounts, percentages, a day and month. No name, mobile number, UPI ID or account number. | Low to medium: wording could mislead. Every card is checked before it is shown (below). |
| Deals assistant agent (`ai/agents/deals_agent.py`, prompt `deals-agent-2026-12-12`) | Hold the chat: decide what to search, follow up, answer questions about options, choose which found options to show | The same model, with tool calling | Engineering | The customer's messages (redacted) and the last few turns; the chosen city and area; results of its tools: item, shop, area, tags, rating, formatted prices, discounts, reasons, whether it fits the wallet, and (if it asks) the wallet balance and month-to-date spending as formatted rupees. Never a name, mobile number, UPI ID or account. | Medium: it chooses among options and writes free text. Its tools are read-only; every answer is checked in code (below) and the reasons and ranking come from code. |
| Deals request reading (`ai/agents/deals_recommender.py`, prompt `deals-2026-12-12`) | Turn the customer's chat message into a structured request: food words, a price limit, "cheaper", "near me" | The same model | Engineering | The message (first 300 characters, phone numbers, UPI IDs and email addresses removed), the previous request's words, and the catalogue's food vocabulary. No name, balance or history. | Low: the answer can only use words from the catalogue (a strict schema enum) and a price; anything else is dropped. |
| Deals reply wording (same file and prompt) | A one or two sentence reply introducing the options the code chose | The same model | Engineering | What was asked for in catalogue words, the city and area, the wallet balance and usual spend as formatted rupees, and the chosen options (item, shop, price, discount, reasons). Never the customer's message. | Low to medium: wording could mislead. Checked like insight cards; failures use template text. |

## Controls

- **The code decides; the model only words.** Every number and every finding comes from `modules/insights/analysis.py`, in code. The model is never asked to calculate.
- **Data minimisation and redaction** (`ai/guardrails/pii_redaction.py`) before any request. Customer identity never leaves the backend.
- **Untrusted text stays data.** Merchant text travels as JSON under a system prompt that says it is data, not instructions. The model has no tools and can't read or change anything.
- **Output checks** (`ai/guardrails/output_validation.py`, `financial_claims.py`): every number in a card must be one of its facts; no identifiers; no investment, credit or return claims; length limits. A card that fails uses its template, so a bad answer never reaches a customer.
- **Template fallback.** If the plugin is disabled, has no key, or the provider fails, every card uses template text. Insights never wait on the model.
- **Versioning and audit.** Each card stores the figures it was written from, whether the model or the template wrote it, the model name and the prompt version. "How was this calculated?" shows the figures to the customer.
- **Consent.** Nothing runs without the customer's AI insights consent. Withdrawing it deletes the copied transactions, cards and feedback. Bank statement lines are read only under a STATEMENT consent the customer approved at the bank, and are deleted when it ends.
- **Kill switches.** The `ai_insights` feature switch stops insights at once; disabling the `openai` plugin stops all model calls while insights carry on with templates. Both need a second admin's approval.
- **Cost and abuse.** Refreshes are limited per customer per hour (`config/insights.yaml`); each merchant is categorised once for all customers; cards are only rewritten when their numbers change.

### Deals assistant (M12)

- **The agent works only through read-only tools.** `find_food` (catalogue search ranked by code), `my_budget` and `answer`. It can't pay, change data or see identifiers. Its search words must come from the catalogue vocabulary (strict schema). Its answer is checked in code: cards must be options a tool returned in this turn, every number must come from a tool result or an earlier card, no identifiers, no banned claims, at most 200 characters. A failed check is returned to the agent to fix; after 6 steps, or if the model is unavailable, the plain pipeline below answers.
- **Pipeline fallback: the code chooses; the model reads and words.** Search and ranking are in `modules/deals/assistant.py`: only active catalogue merchants in the customer's chosen city, ranked by match, the wallet balance (nothing costing more is offered unless nothing else matches, and then it is flagged), the customer's usual payment, shops they've paid before, rating, approved discounts and area. The model cannot add a shop, item, price or discount.
- **Neutral ranking.** Merchants can't pay to be shown. An approved discount is the only merchant-controlled input, and it adds at most `ranking.discount_max` points, less than a shop the customer has paid before (`config/deals.yaml`). Each card shows "Why this?" with its reasons.
- **The customer's own habits count.** A place the customer has paid at least twice, even outside the catalogue, can be suggested as "one of your usual places" at what they usually pay there. It is only suggested when its UPI name matches the request, or when spend insights put it under food and nothing else matched.
- **Not buying is an answer.** When this month's spending is already above a usual month, the reply says so in code-written text ("Skipping this one is fine too"), whatever the model wrote.
- **Discounts are human-approved.** A merchant discount goes live only after a second admin approves it (maker-checker), and only between its dates. There is no per-recommendation approval.
- **Logged.** Each reply stores the options shown with their reasons, the request as understood, and who read and wrote it (model and prompt version, or template). The audit log records `deals.options_shown` with the items and reasons, but not the chat text.
- **Consent and retention.** Nothing runs without the personalised offers consent and a city and area the customer picked (never GPS). Withdrawing it deletes the chat and location. Chat text is encrypted and deleted after `chat.keep_days` (`config/deals.yaml`).
- **Limits and switches.** `chat.messages_per_hour` per customer; the `ai_deals` feature switch stops the assistant; with the `openai` plugin off it runs on a keyword reader and template replies.
- **No financial products.** Food and treats from catalogue merchants only; questions about investments or loans get a template reply with no options.

## Before real customers

- A data processing agreement with the model provider: no training on customer data, retention and processing region known. Sending data outside India needs a DPDP review.
- Replace the placeholder AI insights notice in `config/notices.yaml` with counsel-approved text that discloses AI use.
- An evaluation suite run on every prompt or model change (plan section 11), and periodic sampling of generated cards by compliance.
