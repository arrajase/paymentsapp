# AI governance

How paymentsapp uses AI models, and the controls around them (PROJECT_PLAN.md 7.5 and 8.7, RBI FREE-AI). Update
this file in the same pull request as any change to a prompt, a model, or what data a model receives.

## Model inventory

| Component | Purpose | Model | Owner | Data the model receives | Risk |
|---|---|---|---|---|---|
| Merchant categorisation (`modules/statements/categorizer.py`, prompt `categorise-2026-11-27`) | Put a merchant nobody has categorised yet into one of the fixed spending categories | The `openai` plugin's model, chosen on the admin website | Engineering | The merchant's handle (the part of a UPI ID before `@`) and the bank's narration, both with UPI IDs, email addresses, phone numbers and long numbers removed. No amount, date or customer. | Low: a wrong category changes a spending total, never a payment. Answers outside the category list are discarded. |
| Spend insight wording (`ai/agents/spend_insights_agent.py`, prompt `insights-2026-11-27`) | Turn findings the code has already computed into a short card | The same model | Engineering | Each finding's kind and its formatted facts: category names, rupee amounts, percentages, a day and month. No name, mobile number, UPI ID or account number. | Low to medium: wording could mislead. Every card is checked before it is shown (below). |

Deals (M12) are not built; they will add a row here.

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

## Before real customers

- A data processing agreement with the model provider: no training on customer data, retention and processing region known. Sending data outside India needs a DPDP review.
- Replace the placeholder AI insights notice in `config/notices.yaml` with counsel-approved text that discloses AI use.
- An evaluation suite run on every prompt or model change (plan section 11), and periodic sampling of generated cards by compliance.
