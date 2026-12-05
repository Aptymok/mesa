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

The following implementation is committed on `main`:

- Typed operation, actor, offer, authorization, event, and payment-observation contracts.
- Deterministic authorization bound to the buyer, operation, offer, merchant, amount, currency, and validity window.
- Canonical event hashing and atomic append to DynamoDB.
- Standard Webhooks v1 signature and timestamp verification over original API Gateway request bytes.
- Pey client for `GET /bank-account/:id`, `POST /codi/qr`, and `GET /transaction/:id`.
- Merchant account preflight: the Pey account must be ACTIVE and its registered holder name must match the legal name declared in the merchant-owner consent record. This is a name match, not independent legal KYC.
- Append-only buyer payment authorization and merchant-account consent records, each with a separate revocation record.
- Durable QR-creation intent before the provider POST. The reservation transaction rechecks both buyer authorization and merchant consent, including absence of revocation, before the external call. A timeout is marked `CREATION_UNKNOWN`; the POST is never blindly retried.
- QR webhook normalization against Pey transaction read-back, including transaction ID, QR ID, merchant bank-account ID, amount, PAID status, CODI method, payable type, currency, and payment timestamp.
- DynamoDB payment classification: the first valid transaction can make fulfillment `RELEASE_READY`; a second distinct transaction is recorded as overpayment without releasing fulfillment again; a repeated transaction ID is acknowledged as a duplicate after durable read-back.
- `POST /webhooks/pey` Lambda route: signed events are verified, read back, classified, and receipted before 2xx. Completed webhook IDs are checked before repeating provider calls; transient failures return 5xx for provider retry.
- Cognito JWT actor resolver with default buyer role and admin-assigned merchant-owner group plus a merchant binding that the public app client cannot write. `GET /operations/{operationId}/passport` checks that the authenticated buyer or merchant owner is recorded on the operation.
- Operation Passport reconstruction library reads the durable operation partition, validates the event hash chain against its stored head, reconstructs buyer and merchant consent/revocation records, and reports missing or contradicted evidence without filling gaps.
- AWS CDK definition for API Gateway, Python Lambda, retained DynamoDB evidence table, Cognito participant user pool/client with buyer and merchant-owner groups, authenticated Passport route, and Secrets Manager access for Pey credentials.
- GitHub Actions workflow for Python tests and CDK synthesis.

**Still not implemented:** merchant offer creation/acceptance endpoints, buyer payment authorization endpoint, merchant consent onboarding endpoint, QR creation API route, LLM-backed agent reasoning and tool selection; deployed and operational participant authentication, admin role-assignment workflow, and end-to-end account recovery exercise; complete merchant onboarding and independent proof of legal account ownership; Shopify app installation/OAuth and merchant-facing authorization flows; a separate WordPress plugin deliverable or other brief-specific WordPress integration; fulfillment worker that executes and verifies the merchant's actual action; deployed and operationally exercised Operation Passport API and user interface; and production deployment. The two catalog adapters and deterministic role workflow are implemented as code, but no live store credentials have been connected. No real CoDi payment has been performed by MESA.


## Local verification

On Windows PowerShell, run:

```powershell
.\scripts\verify.ps1
```

On macOS/Linux, run:

```bash
bash scripts/verify.sh
```

These commands install the Python test and CDK dependencies, run pytest, and synthesize the CDK application locally. They do not deploy AWS resources or create CoDi charges.

## Verification status

The observed GitHub Actions checkout failure was caused by a Git object-format mismatch: the repository exposes 64-character SHA-256 object IDs, while actions/checkout initialized a SHA-1 repository (`fatal: mismatched algorithms: client sha1; server sha256`). The workflow now downloads the public source archive.

**Observed CI run:** all 54 Python tests passed (`54 passed in 0.11s`). CDK synthesis then failed because the API Gateway method was passed an unsupported `method_options` keyword. That call was corrected to `options`, and the deprecated DynamoDB point-in-time recovery property was replaced with the current specification object in commit `f6a9619`. A rerun against that fix has not yet been observed. Therefore Python tests are validated on the preceding commit; CDK synthesis remains unverified, and no AWS deployment has occurred.


## Commerce adapters

Two independent, read-only catalog connectors now exist:

- **Shopify:** Admin GraphQL API version `2026-10`; reads product variants, prices, product status, aggregate sellable quantity, availability, tracked/untracked state, and up to 20 per-location available quantities per variant (larger location sets are rejected rather than silently truncated). Query pages are capped at 10 variants to bound GraphQL cost. Requires `read_products` and `read_inventory` scopes plus a merchant-issued Admin API token.
- **WooCommerce:** REST API `wc/v3`; reads the store currency, published simple/external/grouped products, and published variations for variable products. Uses HTTPS Basic Authentication with a read-only consumer key/secret and follows the documented `X-WP-TotalPages` pagination headers.

Both adapters normalize into a provider-neutral catalog observation contract, preserve unknown stock as null, retain source identifiers and observation timestamps, and do not reserve, update, or otherwise mutate merchant inventory. They are connector libraries, not complete sponsor-bounty submissions: Shopify app installation/OAuth, a WordPress plugin or other deliverable required by the official WordPress brief, merchant-facing authorization screens, webhooks, live store credentials, and end-to-end merchant tests remain outstanding. The WooCommerce REST adapter is not itself a WordPress plugin. No merchant store credentials have been connected, so no real catalog has yet been observed.

Official references:
- Shopify Admin GraphQL: https://shopify.dev/docs/api/admin-graphql/2026-10/queries/productVariants
- Shopify inventory levels: https://shopify.dev/docs/api/admin-graphql/2026-10/objects/InventoryLevel
- WooCommerce REST API v3: https://woocommerce.github.io/woocommerce-rest-api-docs/


## Multi-agent catalog workflow

The first executable role chain is implemented in `src/mesa/catalog_workflow.py`:

1. `RequestAgent` validates the buyer's declared item, quantity, currency, and optional unit-price limit.
2. `SupplierAgent` performs a real read-only catalog request through the Shopify or WooCommerce adapter.
3. `OfferEvaluationAgent` compares provider observations with the request while preserving unknown inventory and provider availability signals.
4. `CoordinatorAgent` selects a candidate only for the next human decision: merchant confirmation.

Each execution and handoff is appended to the operation's hash-linked DynamoDB event chain as it occurs. The normalized catalog observations that influenced the decision are also persisted (up to 25 matching items, including the selected candidate; truncation is explicit). Supplier failures are also recorded. A sufficient catalog quantity is not treated as a reservation or accepted offer; unknown stock and shortfalls remain explicit review states.

These role agents are deterministic Python components today. **No LLM provider is connected yet, and this workflow has not been operationally exercised against a live merchant store.** It is implemented code, not a claim that a model-driven autonomous agent system or full commerce transaction is complete.

## AWS infrastructure baseline

The CDK stack defines API Gateway routes `GET /health`, `POST /webhooks/pey`, Cognito-protected `POST /operations`, and Cognito-protected `GET /operations/{operationId}/passport`; a Python 3.12 Lambda; a retained DynamoDB operation-event table with point-in-time recovery; and a Cognito user pool/client with buyer and admin-assigned merchant-owner groups. It imports two Secrets Manager values by name: `mesa/pey/api-key` and `mesa/pey/webhook-secret`. The stack has not been synthesized or deployed to an AWS account.


## Pey integration references

- CoDi API: https://docs.pey.mx/docs/api/codi-api/
- CoDi QR payment webhook: https://docs.pey.mx/docs/webhooks/codi/qr/
- Transaction read-back: https://docs.pey.mx/docs/api/get-transaction/

The current implementation and verification state is recorded in this README and in the code. The CI workflow was updated to download the repository source archive because the runner's Git checkout failed on the repository's SHA-256 object format. No passing CI run or successful CDK synthesis has yet been observed.


## Latest CI observation — 5 December 2026

GitHub Actions run 140 (`47567575662`) for commit `11b461aba7b1cfee5ecc41e660a2f6278f86509eef5d5bf6985f2e96226e9a02` completed successfully. The workflow's test step and AWS CDK synthesis step both completed with success. This verifies the repository's current test suite and infrastructure synthesis for that commit; it does not mean the stack has been deployed or exercised in AWS.


## Latest CI observation — 5 December 2026 (Passport correction)

GitHub Actions run 145 (`47570656335`) for commit `fab9ed07a57b3413de2695219e91756a12d7743a90554375ad066ded8067bd98` completed successfully. Both the Python test step and AWS CDK synthesis step report success. The run includes the Passport regression test for reconstruction of the buyer-declared request. This is CI/synthesis evidence only; no AWS deployment or live runtime exercise is implied.
