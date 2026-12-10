# MESA Shopify app package

This package contains the Shopify CLI app configuration and the MESA-hosted offline OAuth callback. It requests only `read_products` and `write_orders`. The OAuth authorization request deliberately omits per-user token mode so Shopify issues an offline access token.

## Setup

1. Create a Shopify app in the Shopify Dev Dashboard and set its app URL to the deployed MESA API base URL.
2. Set the allowed redirect URL to the exact `redirect_uri` stored in Secrets Manager at `mesa/shopify/app-credentials`. That secret must contain `client_id`, `client_secret`, and `redirect_uri`. Do not put credentials in this repository.
3. Set the app scopes to `read_products,write_orders`. Subscribe to `orders/create` and `orders/updated`; the webhook URI is `/webhooks/shopify`.
4. Configure `application_url` and `redirect_urls` in `shopify.app.toml` with the actual MESA API URL, then run `npm install` and `npm run shopify:app:deploy` from this directory using an authorized Shopify CLI session.
5. An authenticated merchant owner starts installation with `POST /merchants/{merchantId}/shopify/install` and body `{"shop_domain":"store.myshopify.com"}`. Shopify returns to `GET /connectors/shopify/callback`; MESA validates Shopify HMAC and one-time state, exchanges the code, reads effective scopes, and stores the offline token in Secrets Manager.
6. The merchant must separately record current MESA write consent through `POST /merchants/{merchantId}/write-consents`. A connected Shopify app is not purchase authority.

## Exact provider scopes

- `read_products`: provider catalog observation.
- `write_orders`: provider order creation. This scope is re-read from Shopify before consent is accepted and before each order write.
- Offline token: obtained through the standard OAuth code exchange without the per-user grant option. The callback persists `token_mode=offline`.

Webhooks preserve the raw body, verify `X-Shopify-Hmac-Sha256` using the app client secret, deduplicate by Shopify webhook ID, perform Admin API read-back, and append the result to the operation Passport.

This package has not been installed in a live Shopify store. The OAuth flow and webhook path are implemented in MESA source, but live app registration, secret provisioning, Shopify CLI deployment, and provider-side validation remain external setup steps. No order or inventory write is performed during installation.
