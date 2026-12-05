# MESA AWS infrastructure

This CDK app defines the first deployable infrastructure slice:

- API Gateway REST API.
- Python 3.12 Lambda entry point.
- DynamoDB operation-event table with on-demand billing, AWS-managed encryption, and point-in-time recovery.
- Retain policy for the evidence table.
- A health endpoint that explicitly reports readiness as incomplete.

## Synthesize

From this directory:

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cdk synth
```

## Deploy

Deployment is intentionally not claimed or performed by committing this infrastructure. It requires an authorized AWS account, configured credentials, CDK bootstrap in the target environment, and an explicit production-readiness review.

The health endpoint only confirms that API Gateway and Lambda respond. It does not mean CoDi, merchant onboarding, actor authentication, or production payment verification is operational.
