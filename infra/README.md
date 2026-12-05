# MESA AWS infrastructure

This CDK app defines the current deployable infrastructure slice:

- API Gateway REST API.
- Python 3.12 Lambda entry point.
- DynamoDB operation-event table with on-demand billing, AWS-managed encryption, point-in-time recovery, and retain policy.
- `GET /health` endpoint, which explicitly reports readiness as incomplete.
- `POST /webhooks/pey` endpoint for Standard Webhooks verification, Pey transaction read-back, and durable payment classification.
- IAM read access to two pre-existing AWS Secrets Manager secrets.

## Required secrets

Create these secrets in the target AWS account before deploying:

- `mesa/pey/api-key`: the raw Pey API key as the secret string.
- `mesa/pey/webhook-secret`: the raw Standard Webhooks `whsec_...` secret string.

Do not put either value in source code, CDK context, environment files committed to Git, or issue comments. The CDK stack imports the secrets by name and grants the Lambda read access.

The webhook endpoint validates the signature against the original API Gateway body bytes, reads the transaction from Pey, verifies that the transaction matches the QR webhook, then records payment state and a durable webhook receipt before returning 2xx. Transient provider or persistence errors return 5xx so Pey can retry. Unsupported signed event types are durably classified as ignored.

## Synthesize

From the repository root:

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -r infra/requirements.txt
python infra/app.py
```

This synthesizes the CloudFormation template locally. It does not deploy resources.

## Deploy

Deployment is intentionally not claimed or performed by committing this infrastructure. It requires an authorized AWS account, configured credentials, CDK bootstrap in the target environment, the two Secrets Manager values, and an explicit production-readiness review.

The health endpoint only confirms that API Gateway and Lambda respond. It does not mean merchant onboarding, actor authentication, fulfillment execution, or end-to-end production payment has been validated.


## Participant identity

The stack also defines a Cognito User Pool and app client:

- Self-sign-up with verified email; an authenticated user with no role group is treated as a buyer.
- The `buyers` and `merchant_owners` groups are defined.
- Merchant-owner membership and the `custom:merchant_id` attribute must be assigned by an administrator. The app client can read that attribute but cannot write it.
- API Gateway applies the Cognito authorizer to `GET /operations/{operationId}/passport`. The Lambda then checks that the caller is the buyer or the recorded merchant owner for that operation.
- Email verification and Cognito authentication are not legal KYC or independent proof of business/account ownership.

No hosted login domain or front-end is configured. The stack has not been synthesized or deployed, and no Cognito user has been created.
