# MESA — Product Interface Direction

Status: proposed product design specification. This document defines the visual and interaction direction; it is not evidence that a web application exists or has been implemented.

## Product position

MESA is a coordination and evidence layer for real commercial operations. It is not a conventional product catalog, storefront, or marketplace that owns the transaction. The interface must make the commercial agreement legible: who requested, which merchant responded, what was actually observed, what the merchant confirmed, what the buyer authorized, what the payment provider confirmed, and what fulfillment evidence exists.

The primary product advantage is operational clarity and trust, not visual novelty.

## Visual direction

Use a high-contrast, editorial operations interface: warm off-white canvas, near-black typography, restrained cobalt for active navigation and links, amber for pending human decisions, green only for independently verified completion, and red only for blocked or failed states. Avoid gradients, glassmorphism, oversized rounded cards, decorative dashboards, fake activity feeds, and marketplace-style product-card grids.

Suggested tokens:
- Canvas: #F6F5F1
- Surface: #FFFFFF
- Ink: #17191C
- Muted text: #66707A
- Border: #D9DDE1
- Primary: #2457D6
- Pending / human action: #B7791F
- Verified / completed: #237A52
- Blocked / failed: #B43B36
- Monospace evidence: #343A40

Typography:
- Interface and reading: Inter or a comparable highly legible sans-serif.
- Identifiers, timestamps, amounts, source references, and event details: IBM Plex Mono or equivalent.
- Use tabular numerals for prices, quantities, and timestamps.

## Information architecture

### Buyer workspace
1. **Requests** — create and follow a request; show the declared item, quantity, currency, notes, and creation time.
2. **Offers** — compare only merchant-confirmed offers. Catalog observations must be visibly labeled as observations, never presented as accepted offers.
3. **Decision** — show merchant, item/variant, unit price, total, currency, availability statement, conditions, expiry, and source evidence. The buyer authorizes this exact offer.
4. **Payment** — display QR creation and payment state separately. A generated QR is not a completed payment. Payment becomes verified only after signed provider notification and transaction read-back.
5. **Operation Passport** — a chronological, inspectable record of declarations, observations, confirmations, authorizations, payment evidence, and fulfillment.

### Merchant workspace
1. **Incoming requests** — requests that the merchant is permitted to review.
2. **Catalog connection** — provider, store identity, granted read-only scopes, connection health, and last successful observation. Never expose or echo credentials.
3. **Review and confirm** — show the exact catalog source, observed price, stock signal, timestamp, and unknowns. Merchant owner must explicitly confirm the offer and its terms.
4. **Payment account** — separately consent to a destination account; show consent status and revocation.
5. **Fulfillment** — show only actions permitted by verified payment and merchant policy; record the outcome and evidence.

## Primary screen composition

Desktop uses a fixed, narrow left navigation rail and a wide content canvas. The main column is optimized for one active operation, not a dense dashboard. A right-side evidence inspector can show provenance, timestamps, source references, and event history without interrupting the decision flow.

The operation page should use a persistent horizontal stage line:
Request → Catalog observed → Merchant confirmed → Buyer authorized → Payment verified → Fulfillment verified.

Each stage has a semantic state:
- Not started
- In progress
- Awaiting buyer
- Awaiting merchant
- Verified
- Blocked
- Unknown

Do not infer stage completion from the existence of a related record. A QR record does not mean paid; a merchant's stock observation does not mean reserved; a completion declaration does not mean independently verified fulfillment.

## Interaction rules

- One dominant action per screen, always labeled with the actor who must perform it.
- Human authority is explicit: “Confirm offer as merchant” and “Authorize this exact offer” rather than generic “Continue”.
- Show the full price and conditions before authorization; never hide fees or expiry in a collapsed panel.
- Preserve the difference between observed, declared, derived, inferred, simulated, and unknown data in plain-language labels.
- Every consequential action has a confirmation summary and a durable receipt/result view.
- Disable actions when required evidence or authority is missing; explain the missing requirement in human language.
- Provide a compact event timeline and downloadable/shareable Operation Passport view.
- Responsive mobile layout must preserve decision-critical facts and action order; no horizontal-scroll-only workflows.

## Visual hierarchy

1. Current decision and responsible actor.
2. Exact commercial terms: item, quantity, amount, currency, expiry, conditions.
3. Evidence quality and source timestamp.
4. Secondary operational context and event history.

## Accessibility and usability

Target WCAG 2.2 AA contrast, keyboard operation, visible focus, semantic headings, clear error summaries, reduced-motion support, and touch targets of at least 44px. Status must never be conveyed by color alone.

## What makes MESA distinct

The interface should make it immediately obvious that MESA does not silently convert a catalog result into an offer, an offer into authorization, a QR into payment, or a completion claim into verified fulfillment. Every transition has an accountable actor, an explicit authority boundary, and a reconstructable record.

## Implementation boundary

The repository currently contains backend APIs, commerce adapters, payment workflows, and CDK infrastructure, but no web/mobile frontend, hosted login domain, or deployed application. This specification is a design decision for the future interface, not a claim that the interface has been built.
