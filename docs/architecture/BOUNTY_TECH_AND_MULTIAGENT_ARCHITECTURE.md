# MESA — Pey bounty technology and multi-agent architecture

**Status:** Architecture baseline, 5 December 2026  
**Repository:** `Aptymok/mesa`, default branch `main`

## 1. What the sponsor actually requires

The published Pey prize page lists these mandatory technologies for bounty eligibility:

| Layer | Required technology | Constraint |
|---|---|---|
| Infrastructure | AWS CDK | The project is deployed with CDK |
| API | AWS Lambda + API Gateway | Lambda functions are written in Python |
| Persistence | Amazon DynamoDB | Required if the project stores data |
| Payments | Pey CoDi API | The product must use Pey's API as part of its real flow |

Official source: https://pey.build/prizes

**Important:** The published prize page does not name a required multi-agent framework, model vendor, or agent SDK. Therefore, do not claim that Strands, LangGraph, Bedrock Agents, OpenAI Agents SDK, or another framework is sponsor-mandated. The multi-agent design is a MESA product requirement; the mandatory bounty deployment stack is the AWS/Python stack above.

## 2. Multi-agent architecture

MESA must be multi-agent in behavior and execution, not merely a single chatbot with role labels. Each agent has a bounded responsibility, explicit inputs/outputs, permitted tools, and an auditable handoff.

| Agent | Responsibility | Must not do |
|---|---|---|
| Coordinator | Create and track the operation plan; route tasks | Authorize money movement or invent completion |
| Request | Turn a buyer's intent into a structured request | Invent quantities, deadlines, or preferences |
| Supplier | Query merchant-provided catalog, stock, price, and availability | Commit inventory or accept an order without merchant authority |
| Offer Evaluator | Compare offers against buyer constraints | Treat inferred or stale facts as current offers |
| Authorization Gate | Enforce explicit human/merchant approvals | Delegate approval to an LLM |
| Payment | Create Pey CoDi messages after authorization; verify webhook and transaction read-back | Create an unauthorized charge or infer payment from a screenshot/message |
| Fulfillment | Trigger the approved next step after verified payment | Release goods/services on an unverified event |
| Evidence / Passport | Reconstruct the operation timeline and evidence lineage | Rewrite history or label missing events as rejected |
| Shopify Adapter | Map Shopify order/product events to MESA contracts | Share implementation with the WooCommerce bounty deliverable |
| WooCommerce Adapter | Map WooCommerce order/product events to MESA contracts | Share implementation with the Shopify bounty deliverable |

## 3. Runtime model

- Python agent modules and deterministic policy services execute behind AWS Lambda.
- API Gateway exposes authenticated operation and integration endpoints.
- DynamoDB stores operation state, append-only events, idempotency records, and integration mappings.
- AWS CDK owns the deployable infrastructure definition.
- The LLM/model adapter is replaceable and must not hold payment or merchant authority.
- Agent-to-agent handoffs are structured, validated, and persisted as operation events.
- The authorization gate and payment/fulfillment invariants are deterministic code paths.

The first implementation should prefer a small number of Lambda entry points and shared Python packages over one Lambda per agent. Logical agent boundaries do not require wasteful infrastructure fragmentation.

## 4. Payment invariants

1. Each merchant is onboarded and receives funds into its own authorized destination account.
2. No pooled, custodial, split, or pass-through account.
3. A charge requires an explicit authorization linked to the operation, merchant, amount, and payment purpose.
4. Verify Pey webhook signatures against the raw request body.
5. Read back the transaction from Pey before marking the operation paid.
6. Verify transaction identity, merchant/QR association, amount, status, and payment method.
7. Repeated webhook delivery for the same transaction ID is idempotent.
8. A second distinct transaction ID is recorded as a second payment/overpayment; it must not repeat the commercial fulfillment action.
9. Missing webhook evidence is `NOT_OBSERVED`, not `REJECTED`.

## 5. Bounty separation

- MESA Core: operation contracts, agent orchestration, authorization boundary, payment lifecycle, event history, Operation Passport.
- Shopify Bounty Deliverable: Shopify-specific app/extension/adapter and its own deployment/configuration/documentation.
- WordPress Bounty Deliverable: WordPress/WooCommerce-specific plugin/adapter and its own deployment/configuration/documentation.

Do not submit the same deliverable to both sponsors. Keep the two integrations independently testable and packageable. Before final submission, resolve the exact IP and license boundary against each bounty brief and the hackathon rules.

## 6. MVP execution sequence

1. Create an operation and buyer request.
2. Obtain a real merchant offer and current availability.
3. Present the offer and obtain explicit buyer authorization.
4. Create a Pey CoDi charge for the authorized merchant and amount.
5. Receive and verify the signed webhook.
6. Read back the transaction from Pey.
7. Record payment confirmation idempotently.
8. Release the bounded fulfillment action.
9. Generate the Operation Passport from persisted evidence.

## 7. Evidence labels

Use explicit epistemic labels in the product and logs: `OBSERVED`, `DECLARED`, `DERIVED`, `INFERRED`, `SIMULATED`, `NOT_OBSERVED`, and `BLOCKED`. Do not coerce missing values to zero or convert a plan into a completed action.

## 8. Official references

- Pey prizes and bounty technology: https://pey.build/prizes
- Hackathon rules: https://hackatonmexico.com/reglas
- Pey CoDi API: https://docs.pey.mx/docs/api/codi-api/
- Pey QR creation: https://docs.pey.mx/docs/api/create-qr/
- Pey QR webhook: https://docs.pey.mx/docs/webhooks/codi/qr/
- Pey webhook signature verification: https://docs.pey.mx/docs/webhooks/introduction/
- Pey transaction read-back: https://docs.pey.mx/docs/api/get-transaction/
- Shopify webhooks: https://shopify.dev/docs/api/webhooks/latest
- WooCommerce webhooks: https://developer.woocommerce.com/docs/apis/rest-api/v3/webhooks/


## 9. Implementation corrections — review adopted 2026-12-05

### 9.1 Actor authentication and authorization evidence

Every buyer, supplier, merchant operator, and reviewer action must be attributable to an authenticated actor. An authorization record is not valid evidence if it cannot establish who approved it, what operation/offer/merchant/amount was approved, and when.

MVP authentication decision:
- Prefer Amazon Cognito when it can be configured without jeopardizing the delivery schedule.
- If Cognito setup is a material blocker, use a short-lived, single-use, cryptographically signed participant link. The token must be bound to actor identity, operation ID, permitted action, expiry, and a unique nonce. Store only a token hash / nonce-consumption record. Consume it atomically and reject replay, expiry, wrong-operation use, and privilege escalation.
- Never use an unguessable URL alone as proof of identity. The link must be issued to a verified contact channel and the issuance event must be recorded.
- Merchant authorization and buyer authorization are separate authority scopes.

### 9.2 Webhook raw-body signature verification

The Pey webhook handler must verify the Standard Webhooks signature over the exact received request bytes before parsing or normalizing JSON.

For API Gateway + Lambda:
1. Read the original request body and inspect isBase64Encoded.
2. If base64 encoded, base64-decode to the original bytes exactly once.
3. Otherwise encode the gateway-provided body using the documented request encoding without JSON reserialization.
4. Verify the signature over those exact bytes and the required webhook headers.
5. Validate the signed timestamp against a bounded tolerance window to mitigate replay.
6. Only after signature and timestamp validation, parse the payload and validate event identity and schema.

Do not parse JSON and serialize it again before signature verification. Preserve the raw body or its cryptographic digest and the relevant signature metadata for audit, without logging secrets.

### 9.3 Idempotent webhook response contract

Webhook event deduplication and payment transaction deduplication are distinct concerns.

- First valid delivery: persist the provider event and transaction association; apply the allowed state transition once; return 2xx after durable acceptance.
- Exact provider-event retry: if the signature is valid and the event was already durably accepted, return 2xx without repeating side effects.
- Same transactionId delivered in a different valid event: record delivery/association as appropriate, do not repeat the payment transition or fulfillment action, and return 2xx after recognizing the already-processed transaction.
- New distinct transactionId against the same QR: persist as another payment / overpayment condition; do not release fulfillment again; return 2xx after durable recording.
- Invalid signature, invalid timestamp, malformed payload, or transient storage failure: return an appropriate non-2xx response so the sender can reject or retry according to its contract. Never acknowledge an event before durable acceptance.

The handler must distinguish “duplicate already processed” from “failed to persist”. A conditional-write conflict caused by a known duplicate is an acknowledged idempotent outcome, not an unhandled error.

### 9.4 Prior SFI components and truthful declaration

SFI's reusable foundations are TypeScript implementations in a separate institutional repository. MESA's mandatory API/runtime stack is Python. Therefore:
- Reuse the documented design principles and data contracts: epistemic states, source/lineage, canonical event representation, hash chaining, atomic append, provenance reconstruction, and explicit unresolved gaps.
- Reimplement the required MESA runtime in Python. Do not import the TypeScript source into the MESA runtime or claim direct code reuse where none occurs.
- In the Hackathon prior-component declaration, distinguish (a) pre-existing SFI methodology and reference implementations, (b) any actual code copied/adapted, and (c) new Python code authored for MESA during the Hackathon.
- If no SFI source code is copied or adapted, state that the prior work informed the design and that the MESA implementation is a new Python implementation. Do not represent newly written MESA code as pre-existing SFI IP.

### 9.5 Production readiness decision gate

**Internal go/no-go checkpoint: 2026-12-08, 18:00 Mexico City time.**

By this checkpoint, record the actual state of:
- Pey production credentials and account validation;
- integrator legal/business eligibility and destination-account requirements;
- one real merchant with its own eligible destination account and written authorization;
- ability to create and verify a real low-value CoDi payment safely.

If production prerequisites are not met, mark production integration as BLOCKED and immediately escalate with Pey. A sandbox demo may be retained for development evidence, but it must be labeled SIMULATED/SANDBOX and must not be represented as satisfying the published production requirement. The official Hackathon rules state that projects must function in production; do not lower that requirement based on an informal assumption.

### 9.6 Delivery capacity and bounty sequencing

The target remains the general award plus both distinct bounties. The build sequence is risk-weighted:
1. Implement and exercise the MESA core operation lifecycle, actor authentication, evidence log, and CoDi production path.
2. Build the first adapter against the bounty brief that is actually available and has the clearest acceptance path.
3. Keep the second adapter's interface and package boundary explicit; implement it only after its brief, IP treatment, and remaining time are verified.
4. Pursue both bounties if the two separate deliverables can be completed and legally separated by the deadline. Do not claim both are submission-ready merely because both appear in the architecture.
5. If capacity or sponsor conditions make both impossible, record the evidence and decision; do not silently drop one.

This sequencing is a delivery-risk control, not a change to the declared ambition to pursue both.

### 9.7 Minimum multi-agent acceptance

The MVP must demonstrate actual agent handoffs, not role labels in a single prompt. At minimum:
- Request Agent structures a buyer need from actor-supplied input.
- Supplier Agent retrieves a current merchant offer from an authorized source.
- Offer Evaluation Agent compares the offer against the request using sourced fields.
- Coordinator Agent routes the work and records each handoff.
- Evidence Agent records inputs, outputs, actor identity, timestamps, and provenance for each handoff.
- A deterministic authorization service gates charge creation; it is not an LLM agent and cannot be bypassed by agent output.

Each agent has a bounded contract, permitted tools, and explicit failure/unknown states. The LLM cannot invent availability, grant authority, approve a charge, or declare payment/fulfillment complete.
