# MESA

**Los acuerdos mueven el mundo. MESA los coordina.**

MESA is an independent, multi-agent coordination platform for real economic operations between people and small businesses. It coordinates requests, offers, explicit human authorization, CoDi payments, fulfillment, and an auditable Operation Passport.

MESA is not a marketplace that takes custody of money. Each merchant remains the payee for its own transactions. MESA does not aggregate, hold, split, route, or redistribute funds.

## Hackatón México 2026

MESA is being built to compete for:
- The general Hackatón México award.
- The Pey Shopify Bounty.
- The Pey WordPress Bounty.

The Shopify and WooCommerce integrations must be separate, independently demonstrable bounty deliverables. They must not be treated as one interchangeable connector.

## Required bounty technology

The published Pey bounty requirements specify:
- **AWS CDK**: the project infrastructure must be deployed with CDK.
- **AWS Lambda + API Gateway**: API functions must be written in **Python**.
- **Amazon DynamoDB**: required when the application persists data.
- **Pey CoDi API**: create payment messages, receive signed webhooks, and verify transaction outcomes.

The published requirements do **not** prescribe a particular multi-agent framework or LLM provider. MESA will implement a genuine multi-agent architecture in Python, within the required AWS deployment model. The model/provider choice remains an explicit implementation decision, not an assumed sponsor requirement.

## Multi-agent system

The planned agent roles are:
1. **Coordinator Agent** — decomposes an operation into bounded tasks and tracks dependencies.
2. **Request Agent** — structures the buyer's request and clarifies missing information.
3. **Supplier Agent** — obtains current offers and availability from participating merchants; cannot accept an order or reserve inventory without merchant authority.
4. **Offer Evaluation Agent** — compares valid offers and explains trade-offs using sourced facts.
5. **Authorization Gate** — a deterministic policy boundary requiring explicit human approval before a charge or binding commitment.
6. **Payment Agent** — creates the Pey CoDi payment message only after authorization and validates payment events.
7. **Fulfillment Agent** — releases only the fulfillment action permitted by a verified payment and merchant policy.
8. **Evidence Agent** — assembles the append-only operation history and Operation Passport.
9. **Shopify Adapter Agent** — a separately packaged Shopify integration.
10. **WooCommerce Adapter Agent** — a separately packaged WordPress/WooCommerce integration.

Agents may propose, retrieve, classify, and coordinate. They may not fabricate facts, grant themselves authority, authorize payments, or silently convert uncertainty into confirmation. High-impact actions are enforced by deterministic application policy, not by an LLM's assertion.

## Product flow

Request → real offer → explicit authorization → Pey CoDi charge → signed webhook → transaction read-back → bounded fulfillment action → Operation Passport.

## Project status

This repository is the independent MESA product repository. Implementation status must be reported from committed code and exercised tests. A plan, mock, sandbox-only payment, or generated demo data is not evidence of a production payment flow.

## Working principles

- Real participants and real merchant authorization.
- No fake offers, payment events, inventory, or fulfillment.
- Idempotent handling of webhook retries and distinct transaction IDs.
- Explicit separation of observed, declared, derived, inferred, simulated, and missing information.
- Shopify and WooCommerce bounty deliverables remain separable from the MESA core.
- Keep SFI institutional systems and data isolated; MESA is its own product and runtime.


## Implemented code (5 December 2026)

The first Python core slice is now committed on main:

- Typed operation, actor, offer, authorization, event, and payment-observation contracts.
- Deterministic charge authorization bound to the authenticated buyer, operation, offer, merchant, amount, currency, and validity window.
- API Gateway raw-body recovery and Standard Webhooks v1 signature/timestamp verification before payload parsing.
- Focused tests for authorization binding, signature tampering, stale timestamps, and base64 request-body recovery.
- GitHub Actions CI installs the package on Python 3.12 and runs the test suite on pushes to main and pull requests.

**Not implemented yet:** production actor authentication, durable creation of payment intents and QR state, webhook-to-operation Lambda processing, merchant onboarding, fulfillment execution, and Shopify/WooCommerce adapters. No production payment has been performed.


## AWS infrastructure baseline

The repository now includes an AWS CDK application under `infra/` defining API Gateway, a Python 3.12 Lambda, and a retained DynamoDB operation-event table with point-in-time recovery. The only exposed route at this stage is `GET /health`; it explicitly reports readiness as incomplete. The infrastructure has not been synthesized or deployed to an AWS account.


## Verification status

The observed GitHub Actions checkout failure is caused by a Git object-format mismatch: the repository exposes 64-character SHA-256 object IDs, while actions/checkout initializes a SHA-1 repository (`fatal: mismatched algorithms: client sha1; server sha256`). The workflow has been changed to download the public source archive instead of using Git transport. The updated workflow has not yet produced an observed passing run; tests remain unverified.


## Pey integration references

The Python client now implements the documented production endpoints `POST /codi/qr` and `GET /transaction/:id`. The QR client requires an explicit merchant bank-account ID, a fixed positive amount, and operation/authorization/offer references in flat metadata. It does not automatically retry QR creation. The normalizer accepts a payment only when the signed QR webhook and Pey transaction read-back agree on transaction ID, QR ID, amount, PAID status, CODI method, and MXN currency.

Official API reference: https://docs.pey.mx/docs/api/codi-api/
QR payment webhook: https://docs.pey.mx/docs/webhooks/codi/qr/
Transaction read-back: https://docs.pey.mx/docs/api/get-transaction/
