# Shopify permission and verification contract

- Merchant explicitly consents to MESA order creation.
- OAuth grants effective `write_orders`.
- Token mode is offline and bound to the registered shop domain.
- Scope read-back is performed against the installed app's current access scopes.
- MESA persists consent ID, owner identity, credential reference, effective scopes, verification timestamp and expiry.
- Before each order write, MESA revalidates consent, token validity, shop identity and effective scope.
- MESA independently reads the variant price before creation and the order total after creation.
- Any missing permission, expired consent, price mismatch, or unknown provider outcome blocks further execution pending reconciliation.

This file is a contract, not evidence of a live Shopify installation.
