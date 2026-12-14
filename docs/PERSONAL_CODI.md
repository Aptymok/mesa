# Personal CoDi collection pilot — operating boundary

This implements a separate owner-scoped collection flow. It does not create commercial offers, act as a wallet, initiate outgoing bank debits, or receive customer funds in a MESA account.

## Activation

1. The participant requests activation from My Profile / Request Money. This records intent, not approval.
2. Register the participant's own receiving account in the Pey portal and confirm it is CoDi ACTIVE. Before enabling non-commercial collections, obtain the provider's confirmation that the use and MESA's technological-provider relationship are authorized. See https://pey.mx/legal/terminos-api clauses 3.3, 3.8, 4.1, 5.4. Do not use a shared platform API key or somebody else's receiving account.
3. An authorized operator, after checking the participant identity and account ownership, provisions a secret in AWS Secrets Manager, named mesa/personal/<sha256 of authenticated Cognito subject>/pey. Only the operator may write this secret. Required JSON fields: personal_collections_approved (true), api_key (that participant's own approved key), bank_account_id, account_holder_name and provider_approval_reference (a real approval reference). No secrets in Git, browser, or chat. Do not provision an approval on the basis of a self-declaration alone.
4. The participant verifies the account in MESA. Every creation repeats the active account, person entity and holder-name check.

## Processing

The participant confirms an MXN 0.01–10,000.00 fixed-amount collection. MESA reserves the request before one provider POST, then stores the returned QR. The payer reviews and authorizes in their own bank app. A personal request does not grant debit authority. MESA adds no fee; provider and bank terms apply. The pilot limit is a MESA design decision, not a provider limit.

The participant can refresh receipts through the documented provider QR transaction endpoint. Matching paid CoDi transaction records are retained; mismatches, multiple receipts or partial provider coverage are flagged for review. This is provider read-back, not signed-webhook corroboration, CEP or a commercial operation's hash-chain passport. Human-readable and machine-readable exports omit active QR payloads. Do not merge these metrics with verified commercial payment metrics.

An uncertain QR creation is never automatically retried. New requests are blocked when the current history contains an uncertain creation or has partial coverage (bounded 50 records). An operator must inspect the original provider outcome; this version intentionally has no automatic resolution or bypass. Each QR may be payable more than once until expiry. Do not treat a first payment as cancellation.

## Not exercised / open

No personal provider authorization, credentials, active account, production QR, transfer or receipt is asserted by this code or the unit tests. Outgoing arbitrary-recipient payment initiation, direct bank account registration in MESA, automatic webhook corroboration per participant, automatic uncertain-outcome recovery and scalable history pagination are not enabled. Deployment remains separate and authorized. No paid or irreversible call is performed by CI.
