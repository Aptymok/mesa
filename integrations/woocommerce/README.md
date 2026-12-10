# MESA Evidence Bridge for WooCommerce

This is an installable, read-only WordPress plugin package. Copy the `mesa-evidence` directory into `wp-content/plugins/`, activate **MESA Evidence Bridge for WooCommerce**, and grant the integration identity the WordPress capability `manage_woocommerce`.

Read endpoint:

`GET /wp-json/mesa/v1/orders/{order_id}`

Authentication is WordPress REST authentication (Application Password over HTTPS or an authenticated session). The endpoint returns order identity, provider status, total, currency, and MESA metadata. It never creates, updates, cancels, or fulfills orders.

The plugin does not configure MESA merchant consent, create WooCommerce REST API keys, or prove that a REST consumer key has write permission. MESA write execution remains blocked until a separate persisted consent and effective-scope verification is completed. Test in a staging store before production. This package has not been tested against a live WooCommerce installation.
