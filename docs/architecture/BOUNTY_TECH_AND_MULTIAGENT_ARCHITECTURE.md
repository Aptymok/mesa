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
