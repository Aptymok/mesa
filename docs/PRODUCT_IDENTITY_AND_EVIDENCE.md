# MESA — Product Identity and Evidence Contract

## Product identity

MESA is a platform for the verifiable reconstruction of operations performed by people, AI agents and external systems. It is not a payment gateway or marketplace. The Reality Passport is the central product object; CoDi, SPEI/CEP, provider webhooks, MCP tools and IoT are replaceable evidence channels.

## Four surfaces

1. Public Home (`web/index.html`): institutional explanation, participant and observer entry points, public reference lookup.
2. Operations (`web/operations.html`): authenticated participant workspace for needs, offers, authorizations and connections.
3. Reality Passport: private participant-only reconstruction embedded in Operations.
4. Public Evidence Explorer (`web/evidence.html`): unauthenticated lookup of selectively published receipts.

Operational Observatory is a participant-facing view in Operations. `GET /observatory` requires an authenticated participant and derives its output from persisted event records.

## Public evidence contract

`POST /operations/{operationId}/public-evidence` requires an authenticated operation participant and explicit consent for the fixed disclosure scope: causal timeline, timestamps and hashes. `GET /public/evidence/{reference}` is public. Only allowlisted event types, event timestamps, event hashes and limited agent role/version/provider/model fields are exposed. Prompts, responses, request text, actor identities, account data, addresses, phone numbers and secrets are not public fields.

A `VALID` event-chain result means only that the recorded hash sequence is internally consistent. It does not prove the truth of external events. Separately persisted buyer authorizations and provider/IoT evidence are not all cryptographically covered by the same chain.

## Operational Observatory semantics

Every metric includes its definition, source, period, denominator and evidence status. `NOT_OBSERVED` means no source event supports the metric; it must not be interpreted as zero. An agent response is not an operation completion. A payment is verified only when the persisted payment evidence meets the signature/status predicate in the metric implementation.

## Financial evidence levels

- Level 1: provider webhook signature plus direct provider status evidence.
- Level 2: SPEI/CEP metadata. Structural completeness is not cryptographic validation; without a trusted verifier, status remains `NOT_VERIFIED`. Some intrabank CoDi transfers may not generate a SPEI CEP. Tiered evidence records persist privately under the operation and are exposed by the Reality Passport.
- Level 3: extensible bank-originated evidence with an explicit authorization reference.

## Automation and authority

The deterministic QR gate requires a merchant-confirmed offer, active buyer authorization and an authorized merchant receiving account with matching operation, offer, merchant, amount, currency and unexpired terms. QR generation requests collection; the payer must still authorize the payment in their banking app. The gate helper is unit-tested; its automatic invocation from the live authorization endpoint remains pending integration and live-provider acceptance.

## Evidence status at this commit

- Implemented in repository: public landing and explorer UI; participant observatory UI/API; consent-gated public receipt API; evidence-derived metric calculations; private financial-evidence persistence and Passport rendering; deterministic QR authority gate; tests for metric semantics, redaction, CEP status, provider signature gate and QR preconditions.
- Existing runtime: agent execution records persist agent identity/version/responsibility, provider/model, prompt/response snapshots and hashes, handoffs, and the run event when `persist_agent_run` is invoked. Existing tests exercise that persistence path and credential redaction.
- Not empirically observed: real CoDi transaction, live Pey webhook/readback, Banxico CEP verification, direct bank-originated evidence, real IoT actuation/telemetry, or six-month retention exercise.
- Not yet completed: invoke QR gate automatically from the persisted buyer-authorization flow; validate a real CEP cryptographic seal against an authoritative trust chain; operationally exercise public publication and revocation against deployed infrastructure.

No metric or public receipt is seeded with synthetic production activity. No AWS deployment or Vercel action is part of this change.