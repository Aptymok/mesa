# MESA Shopify integration package

This directory defines the Shopify-side requirements for a merchant-installed integration. It is intentionally not represented as a verified Shopify app: no OAuth distribution, live app installation, webhook subscription, or production endpoint has been exercised.

Required Admin API access for order creation is the effective `write_orders` scope with an offline access token. Catalog read access is not order-write authority. The merchant must explicitly approve the requested scope and MESA must independently verify the granted scope before any write is enabled.

For order reconciliation MESA uses the order tag `mesa-idempotency-{first 24 characters of idempotency key}`. A webhook receiver must preserve raw request bytes, verify `X-Shopify-Hmac-Sha256`, deduplicate `X-Shopify-Webhook-Id`, and perform an authenticated Admin GraphQL read-back before treating webhook content as evidence.

Installation and live validation are not yet automated in this repository. Do not configure a production app URL or webhook subscription until the MESA commerce webhook route and per-merchant secret provisioning are deployed and tested.
