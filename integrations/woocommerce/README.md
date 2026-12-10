# MESA Evidence Bridge for WooCommerce

This is an installable, read-only WordPress plugin package. Copy the `mesa-evidence` directory into `wp-content/plugins/`, activate **MESA Evidence Bridge for WooCommerce**, and grant the integration identity the WordPress capability `manage_woocommerce`.

Read endpoints:

`GET /wp-json/mesa/v1/orders/{order_id}`

Authentication is WordPress REST authentication over HTTPS. The order endpoint returns order identity, provider status, total, currency, and MESA metadata. It never creates, updates, cancels, or fulfills orders.

Credential-scope read-back:

`GET /wp-json/mesa/v1/credential-scope`

This endpoint returns the permissions of the authenticated WooCommerce REST API key by reading the matching WooCommerce API key record. It requires an API key whose owner has `manage_woocommerce`. MESA accepts `write` only when the endpoint reports `write` or `read_write`; a normal catalog read does not authorize order creation.

The plugin does not configure MESA merchant consent or create WooCommerce REST API keys. The scope endpoint reads the authenticated key's persisted permission; it does not grant or modify permissions. MESA still requires separate, persisted merchant consent and rechecks the provider permission before each order write. Test in a staging store before production. This package has not been tested against a live WooCommerce installation.
