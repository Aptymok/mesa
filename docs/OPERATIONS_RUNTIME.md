# MESA operation lifecycle and runtime contracts

This document records the implemented contracts separately from live integrations.

## Human-owned needs and coordination

- `POST /v1/needs` records a human declaration. For a buyer with a declared currency, the same DynamoDB transaction creates the linked operation, its initial REQUEST_CREATED event, its RESEARCH_STARTED event, and both event-chain heads. The operation enters IN_RESEARCH; merchant catalog observations and offers can then use the existing operation lifecycle.
- `GET /v1/needs` queries the authenticated owner through `NeedOwnerIndex`. It does not list other participants' needs.
- `PATCH /v1/needs/{needId}/criticality` records the new priority and lane: RED = urgent ten-minute search window, ORANGE = expedited, YELLOW = scheduled. Only RED currently has a timed deadline monitor; no unconfigured ORANGE/YELLOW duration is invented.
- `GET /v1/needs/{needId}/passport` reconstructs the owner-only need event chain, agent runs and agent executions.
- `POST /v1/needs/{needId}/coordinate` runs the existing multi-agent runtime against the need and its linked operation passport. It supplies only persisted catalog observations, merchant offers, authorizations, payment observations and fulfillment receipts. Agent output is persisted against the need's existing `NEED_HEAD` chain. The runtime cannot create supplier facts, merchant offers, buyer authorizations, payments or fulfillment.
- `POST /v1/needs/{needId}/search-result` and `POST /v1/needs/{needId}/completion` remain human-attested operations. A reference string is recorded as a declaration; it is not represented as independently verified evidence unless an evidence-vault record is separately present.

**Live status:** needs can be created, listed by owner, reprioritized and coordinated through the existing agent runtime. Buyer needs with currency are atomically linked to the eight-state operation lifecycle. A real supplier search still requires an authorized merchant catalog connection and credential provisioning. The agent coordinator is not a marketplace crawler.

## Operation lifecycle

The persisted operation state machine is linear and rejects skipped or reversed transitions:

| State code | Human label | Gate |
|---|---|---|
| REQUESTED | SOLICITADA | Buyer creates the operation |
| IN_RESEARCH | EN INVESTIGACIÓN | Authenticated buyer starts research |
| OFFERED | OFERTADA | Merchant owner confirms a persisted offer |
| AUTHORIZED | AUTORIZADA | Buyer authorization is durably recorded and unrevoked |
| IN_EXECUTION | EN EJECUCIÓN | Authorized CoDi QR creation is recorded |
| PAID | PAGADA | Signed provider webhook is read back and payment is durably accepted |
| IN_FULFILLMENT | EN CUMPLIMIENTO | A trusted fulfillment executor begins work after payment |
| COMPLETED | COMPLETADA | Provider reports fulfillment and buyer confirms using buyer-owned evidence |

State, event record, and hash-chain HEAD are updated in one DynamoDB transaction. A model response cannot advance a state or grant authority. A state transition that cannot be durably recorded is reported as pending/reconciliation rather than represented as complete.

## Agent runtime

The runtime registers thirteen agents: coordinator, request analyst, catalog researcher, supplier discovery, connector inspector, offer evaluator, risk assessor, authority guard, payment observer, fulfillment planner, fulfillment executor, and evidence auditor.

The model gateway is provider-neutral and currently implements an OpenAI-compatible HTTP contract. Credentials are injected from Secrets Manager; no key is committed to the repository. Expected secret name: `mesa/model-gateway/credentials`. Its JSON fields are `endpoint`, `model`, and `api_key`.

Authenticated routes: `POST /v1/operations/{operationId}/agent-runs` and `POST /v1/needs/{needId}/coordinate`.

Each run stores the authenticated initiating actor and role, agent identifier/version/responsibility, model/provider/version, sanitized prompt and response snapshots, hashes, output, errors, handoffs, and a hash-chained `AGENT_RUN_RECORDED` event. Agent output is a recommendation/work product only. It cannot authorize a payment, create an order, reserve inventory, or complete fulfillment.

**Live status:** runtime, registry, gateway contract, API route, and persistence are implemented. A real provider call remains pending until the Secrets Manager credential is provisioned and a live request is exercised.

## Connector hub and MCP

- `POST /v1/connectors/discover` parses a submitted HTTPS URL and returns a provider hint and required setup. It rejects IP literals, private/local hosts, query parameters, non-HTTPS URLs, and nonstandard ports. It does not fetch the URL, crawl a site, or bypass access controls.
- `POST /v1/connectors/mcp` registers an owner-approved MCP server as `PENDING_VERIFICATION`.
- `POST /v1/connectors/store` registers a merchant-owned Shopify/WooCommerce store after explicit merchant-owner consent. The catalog-assessment endpoint now requires this registered connector under the same authenticated merchant owner and rejects a credential provider that does not match the registered platform. It stores the normalized URL, detected platform, declared scopes, and a Secrets Manager reference; credentials remain out-of-band and unverified until provisioned.
- Store capabilities distinguish declared read access from write scopes. Even if `orders.create` or `fulfillment.create` is declared, write execution remains `NOT_AUTHORIZED` until a separate authority and provider verification path exists.
- MCP tool declarations are scope-checked and stored as `NOT_AUTHORIZED` until a separate authorization exists. The authenticated handshake endpoint performs protocol initialization and tool discovery; the separate call endpoint executes a selected tool through the existing MCP runtime and records trace events. These endpoints are distinct from the normal agent-run path.

**Live status:** URL safety checks, owner-approved MCP and merchant-store registration, protocol handshake, tool discovery, and the authenticated tool-call path are implemented. A real external MCP server interaction and verified merchant-store credential exchange have not been observed. Tool calls do not grant payment or commerce-write authority.

## Evidence vault and passport

Evidence is stored in a private, versioned S3 bucket with S3 Object Lock governance-mode default retention of 365 days. DynamoDB stores the object version, SHA-256 digest, source reference, uploader, timestamp, and retention metadata. Retrieval is restricted to the operation buyer, merchant participant, or evidence administrator and verifies the digest after reading the exact object version.

Routes:
- `POST /v1/operations/{operationId}/evidence`
- `GET /v1/operations/{operationId}/evidence/{evidenceId}`

The operation passport reconstructs the event chain, offers, authorizations, payment observations, webhook receipts, agent runs/executions/handoffs, evidence metadata, and fulfillment intents/receipts. Agent-run provenance includes the authenticated initiator, agent version and responsibility; secrets and email addresses are redacted from stored prompt/response snapshots. Evidence records carry a minimum six-calendar-month retention marker, while the current S3 Object Lock default is 365 days. Hash validity establishes integrity of the recorded bytes and sequence; it does not prove the truth of a claim or the legal validity of an uploaded document.

## Payment and QR

The API creates a CoDi QR only after the existing buyer authorization and merchant payment-account checks. For signed webhook processing, the API key is selected from the operation's persisted merchant identity when a merchant Pey secret exists; the global Pey secret remains a compatibility fallback. The signed webhook is still verified, and the transaction is read back from Pey before payment is accepted. QR creation or a provider response alone is not evidence of settlement.

## Fulfillment

`FulfillmentExecutor` requires a trusted executor identity, explicit human authorization, an accepted payment, a persisted active buyer authorization, and a merchant-confirmed offer. It persists a deterministic idempotency intent before contacting a provider. Unknown outcomes are marked `OUTCOME_UNKNOWN` and must be reconciled by idempotency key; the create call is not blindly retried.

A provider adapter must implement `create_fulfillment` and `reconcile_fulfillment`. The executor checks the active persisted buyer authorization, its expiry/revocation, and the exact accepted QR transaction, amount, currency, and merchant before starting. Provider status is recorded separately from buyer confirmation. Completion requires an evidence record uploaded by the buyer on that operation and a verified receipt. Authenticated buyer route: `POST /v1/operations/{operationId}/fulfillment/{fulfillmentId}/confirm`.

The commerce adapters expose provider-side idempotency lookup for reconciliation: Shopify searches the MESA order tag; WooCommerce searches candidate orders and accepts only an exact `_mesa_idempotency_key` metadata match. When a create response is lost, MESA can recover an external order identity and independently read its status. A zero-result search remains `OUTCOME_UNKNOWN` and is explicitly not permission to retry. Duplicate provider matches require manual reconciliation.

**Live status:** deterministic adapter/executor contracts cover idempotency lookup and unknown-outcome recovery. The guarded commerce bridge still is not connected to the normal authorized fulfillment API path; persisted merchant write-consent/scope verification, independent price verification, signed Shopify/WooCommerce webhook receivers, and live provider credentials remain unimplemented or unobserved. No live order creation or reconciliation has been performed.

## Deployment and validation boundary

**AWS deployment observed:** GitHub Actions run `49044775604` completed successfully for commit `4298ea7`. Its job log records `MesaStack UPDATE_COMPLETE` in account `206678448700`, region `us-east-1`. The deployed API Gateway base URL is `https://pqau0ioe2g.execute-api.us-east-1.amazonaws.com/v1/`. This supersedes earlier historical notes in this repository that say the stack had not yet been deployed.

The API exposes an unauthenticated `GET /health` contract returning `status=alive`, `readiness=incomplete`, and `production_payments_enabled=false`. The incomplete readiness and disabled production payments are intentional safety states, not a failed deployment. The GitHub CI workflow now performs an external HTTPS smoke check against this endpoint on pushes to `main` and manual runs. A successful smoke check proves reachability from the GitHub-hosted runner only; it does not prove reachability from a participant's browser/network or validate authenticated Cognito flows.

GitHub Actions also runs `pytest`, Python compilation, JavaScript syntax checks, and CDK synthesis. The synchronous API Lambda is configured for 25 seconds; model calls are bounded to 6 seconds and the HTTP agent-run paths are capped at two handoffs and one attempt to fit the API integration window.

Deployment of the backend is therefore **observed**; live provider operations remain **not observed**. No LLM provider call, external MCP session, verified Shopify/WooCommerce store, Pey settlement, real order creation, external fulfillment, IoT device RETURN, or CEP cryptographic verification is claimed by this deployment.

## Pey payment reconciliation client

The Pey client implements the documented paginated read endpoints for paid transactions by merchant bank account (up to 80 records per page) and by CoDi QR (up to 20 records per page). Iterators have a bounded page limit and expose only provider-read transaction records. These methods support recovery research when a webhook was not received; they do not, by themselves, associate a transaction with an operation or advance payment state. The caller must match persisted QR/account/metadata and amount, currency, merchant, and transaction identity, then perform an individual GET transaction read-back before accepting payment. The current API does not yet schedule or invoke this reconciliation automatically.


## Commerce webhook signature primitives

The webhook module now verifies Shopify and WooCommerce HMAC-SHA256 signatures against the exact API Gateway request bytes and requires each provider's delivery identifier header. These are verification primitives with unit coverage; no Shopify/WooCommerce webhook routes, per-store secret resolution, durable receipt processing, or provider read-back handlers are wired into the deployed API yet. A verified signature alone does not establish that an order belongs to a MESA operation.


## Merchant commerce write authority and price verification

Commerce writes now require an authority loader to return explicit persisted consent, effective provider write scope, verified credentials, and the provider-specific token mode. Shopify requires the effective `write_orders` scope and an offline token; WooCommerce requires an independently verified read/write credential scope. A missing condition records `COMMERCE_WRITE_BLOCKED` with `write_execution: NOT_AUTHORIZED` and exact reason codes.

Before creating an order, the executor independently reads the provider's current item price and compares the quantity-adjusted total and currency with the buyer-authorized offer. After creation, it performs an independent order read-back and compares the actual order total and currency. A mismatch or unavailable read-back blocks MESA's acceptance and leaves an explicit reconciliation state. This does not claim that a provider order can be rolled back after an external write.


## Runtime external-action boundary

The normal agent runtime accepts a host-supplied external-action executor. Agents may request bounded external actions in their structured output; the host executes them only through that injected executor, appends returned observations to subsequent agent context, and records failures as `UNKNOWN_OR_BLOCKED`. If no executor is configured, a requested external action blocks the run. The MCP runtime still independently enforces persisted server/tool/principal/scope grants; IoTActuator still independently checks paid operation, active buyer authorization, idempotency and signed physical RETURN. This hook does not itself configure a production executor or grant new permissions.


## Installable commerce integration packages

- `integrations/woocommerce/mesa-evidence` is a WordPress plugin package exposing a read-only WooCommerce order evidence endpoint. It does not create or modify orders and has not been exercised against a live store.
- `integrations/shopify` documents the merchant OAuth scope, offline-token, webhook-signature, idempotency and read-back contract. It is not yet a complete distributable Shopify app; installation and live app/webhook validation are not implemented.
- These packages do not grant MESA write authority. Merchant consent and effective provider scopes remain independently required.

## Commerce webhook and payment recovery services

`CommerceWebhookProcessor` provides a service boundary for per-merchant secret resolution, exact-byte HMAC verification, durable delivery receipts, merchant/operation ownership checks, and independent order read-back. It must be called by a provider-specific HTTP route with a trusted merchant-to-secret/adapter resolver. Those public routes and production resolver are not yet connected to API Gateway.

`PeyPaymentReconciler` reads persisted QR or bank-account transaction observations, matches merchant/operation references and expected amount/currency, performs individual transaction GET read-back, and writes a payment evidence record plus Passport event. It is a callable service, not yet scheduled or invoked by the production API/monitor. A production caller must supply targets reconstructed from persisted payment intents and must run the existing payment-state transition gate; a reconciliation record alone is not proof that the operation state was transitioned.


## Multi-commerce Supplier Discovery

`run_multi_catalog_assessment` refreshes each registered Shopify/WooCommerce provider supplied by the trusted connector registry, preserves each provider's existing hash-linked workflow trace, and consolidates comparable observed offers without creating an offer or authorizing a purchase. A bounded freshness helper classifies observations as fresh or stale and signals when refresh is required. The production API now enumerates registered merchant-store connectors and invokes this multi-provider function when more than one eligible provider is connected. This is implemented in the API route; successful live discovery still depends on real, verified merchant credentials and has not been empirically observed.
