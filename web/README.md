# MESA web interface

This is the first responsive web interface for MESA. It uses the product direction in `docs/architecture/MESA_VISUAL_SYSTEM.md` and the second user-supplied HTML concept as its interaction reference.

## Included

- Responsive buyer workspace with request creation.
- Operation Passport lookup and safe rendering of the API response.
- API health check.
- Explicit states for unavailable authentication and deployment.
- No sample transactions, invented inventory, fake payment confirmations, or client-side role selector.
- DOM rendering uses `textContent` and created elements; API response data is not interpolated into HTML.

## Current integration boundary

The frontend currently calls these endpoints:

- `GET /health` — public API health/readiness.
- `POST /operations` — create a buyer-declared request.
- `GET /operations/{operationId}/passport` — read a passport for an authenticated participant.
- `POST /operations/{operationId}/catalog-assessments` — backend-only, authenticated merchant-owner catalog read; not yet surfaced in this frontend.

The API is Cognito-protected for participant operations. A Hosted UI domain, deployed API URL, deployment, and a Cognito session bridge are not yet configured in this repository. Therefore the request and passport actions remain disabled unless a deployment supplies the public API URL and a trusted authentication bridge.

## Deployment configuration

Set the public, non-secret values in `config.js` after deployment:

- `apiBaseUrl`: API Gateway stage URL.
- `cognitoHostedUiUrl`, `userPoolId`, `userPoolClientId`: Cognito public identifiers/domain.

A future hosted sign-in integration may expose `window.MESA_SESSION.getIdToken()`. The returned Cognito token is held in memory and sent in the API Gateway `Authorization` header. Never put provider secrets or tokens in `config.js`, source control, or local storage.

The API Gateway currently has no configured browser CORS policy. Before hosting this frontend on a different origin, configure a narrow allow-list for the actual frontend origin and the required methods/headers. Do not use wildcard origins with authenticated requests.

## Not yet available in the backend

The interface intentionally does not show fake lists or enable controls for:
- Listing/searching a participant's operations.
- Listing offers and catalog observations.
- User-facing merchant connector onboarding and credential management. A backend catalog-assessment endpoint now exists, but requires a manually provisioned merchant secret in AWS Secrets Manager.
- Merchant account-consent management.
- Payment QR creation and provider settlement view.
- Fulfillment execution and independent verification.

Those screens require corresponding authorized API contracts and a deployed participant identity flow. A QR is not a payment confirmation; a declared completion is not independently verified fulfillment.

## Local preview

Serve this directory with any static HTTP server. The overview and request form render without backend configuration; consequential actions stay disabled until the required API and authenticated session are supplied.