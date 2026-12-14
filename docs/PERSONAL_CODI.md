# Personal CoDi collection pilot — operating boundary

This implements a separate owner-scoped collection flow. It does not create commercial offers, act as a wallet, initiate outgoing bank debits, or receive customer funds in a MESA account.

## Self-service connection

1. Use the Pey portal to create your own account and production API key for your authorized activity. Accept Pey's terms; when applicable notify Pey that MESA is the technology provider (clause 3.8). Personal collections must be within the activity authorized by Pey.
2. In Request Money enter your own API key and legal account-holder name. Connect an account already registered under that key using its Pey bank account ID, or choose Register and provide your own CLABE. The account ID is not the CLABE or a portal payment account identifier.
3. Explicitly confirm ownership, authorized scope and permission to store the credential. MESA calls Pey and saves the key in owner-scoped Secrets Manager only; no manual MESA approval is required. Registration can take up to five business days. Refresh Verify receiving account until Pey reports ACTIVE.
4. If a registration outcome is uncertain, use the recovered provider account ID or check Pey; never repeat the registration blindly. One account per profile in this release; no self-service replacement/rotation yet. Legacy approved secrets remain supported.

The user's declaration is not independent approval by Pey. The provider account status and ownership scope must be checked independently before creating any QR. AWS Secrets Manager storage and API usage may incur charges.

## Processing

The participant confirms an MXN 0.01–10,000.00 fixed-amount collection. MESA reserves the request before one provider POST, then stores the returned QR. The payer reviews and authorizes in their own bank app. A personal request does not grant debit authority. MESA adds no fee; provider and bank terms apply. The pilot limit is a MESA design decision, not a provider limit.

The participant can refresh receipts through the documented provider QR transaction endpoint. Matching paid CoDi transaction records are retained; mismatches, multiple receipts or partial provider coverage are flagged for review. This is provider read-back, not signed-webhook corroboration, CEP or a commercial operation's hash-chain passport. Human-readable and machine-readable exports omit active QR payloads. Do not merge these metrics with verified commercial payment metrics.

An uncertain QR creation is never automatically retried. New requests are blocked when the current history contains an uncertain creation or has partial coverage (bounded 50 records). An operator must inspect the original provider outcome; this version intentionally has no automatic resolution or bypass. Each QR may be payable more than once until expiry. Do not treat a first payment as cancellation.

## Not exercised / open

No personal provider authorization, credentials, active account, production QR, transfer or receipt is asserted by this code or the unit tests. Outgoing arbitrary-recipient payment initiation, account replacement, automatic webhook corroboration per participant, automatic uncertain-outcome recovery and scalable history pagination are not enabled. Deployment remains separate and authorized. No paid or irreversible call is performed by CI.
