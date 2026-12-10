# Shopify permission and verification contract

| Capability | Exact Shopify scope | Evidence required |
|---|---|---|
| Catalog read | `read_products` | Shopify Admin API access-scope read-back |
| Order creation | `write_orders` | Shopify Admin API access-scope read-back plus explicit, unexpired MESA merchant consent |
| Token mode | Offline access token | Standard Shopify OAuth code exchange without per-user grant mode |
| Order webhook | App client secret | HMAC over the exact raw request bytes |
| Order reconciliation | Read access to order data | Independent Admin GraphQL read-back of external order ID and total |

The app asks for only `read_products,write_orders`. MESA maps those provider scopes to its connector's catalog-read and order-create declarations; the declaration itself does not authorize order creation.

The OAuth callback persists an offline token and reads the effective Shopify scopes. Before each write, MESA rechecks the token, current effective `write_orders` scope, merchant consent, buyer payment authorization, and independent price evidence.

This contract does not constitute evidence of a live Shopify installation or successful production order creation.
