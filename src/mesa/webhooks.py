"""Standard Webhooks verification over original API Gateway request bytes."""
from __future__ import annotations

import base64
import hashlib
import hmac
import time
from dataclasses import dataclass
from typing import Mapping


class WebhookVerificationError(ValueError):
    """Webhook authenticity or freshness validation failed."""


@dataclass(frozen=True, slots=True)
class VerifiedWebhook:
    webhook_id: str
    timestamp: int
    raw_body: bytes
    body_sha256: str


def api_gateway_raw_body(event: Mapping[str, object]) -> bytes:
    """Recover bytes exactly as received; never parse and reserialize JSON first."""
    body = event.get("body")
    if not isinstance(body, str):
        raise WebhookVerificationError("Missing or invalid request body.")
    if event.get("isBase64Encoded") is True:
        try:
            return base64.b64decode(body, validate=True)
        except (ValueError, base64.binascii.Error) as exc:
            raise WebhookVerificationError("Invalid base64 request body.") from exc
    return body.encode("utf-8")


def _header(headers: Mapping[str, str], name: str) -> str:
    for key, value in headers.items():
        if key.lower() == name.lower() and isinstance(value, str):
            return value.strip()
    raise WebhookVerificationError(f"Missing required header: {name}.")


def _verify_provider_hmac(
    *, raw_body: bytes, headers: Mapping[str, str], secret: str,
    signature_header: str, identity_header: str, provider: str,
) -> VerifiedWebhook:
    if not secret:
        raise WebhookVerificationError(f"{provider} webhook secret is required.")
    signature = _header(headers, signature_header)
    webhook_id = _header(headers, identity_header)
    expected = base64.b64encode(
        hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).digest()
    ).decode("ascii")
    supplied = signature.removeprefix("sha256=").strip()
    if not hmac.compare_digest(supplied, expected):
        raise WebhookVerificationError(f"{provider} webhook signature is invalid.")
    return VerifiedWebhook(
        webhook_id=webhook_id,
        timestamp=int(time.time()),
        raw_body=raw_body,
        body_sha256=hashlib.sha256(raw_body).hexdigest(),
    )


def verify_shopify_webhook(
    *, raw_body: bytes, headers: Mapping[str, str], secret: str,
) -> VerifiedWebhook:
    """Verify Shopify X-Shopify-Hmac-Sha256 over the exact raw request bytes."""
    return _verify_provider_hmac(
        raw_body=raw_body, headers=headers, secret=secret,
        signature_header="X-Shopify-Hmac-Sha256",
        identity_header="X-Shopify-Webhook-Id", provider="Shopify",
    )


def verify_woocommerce_webhook(
    *, raw_body: bytes, headers: Mapping[str, str], secret: str,
) -> VerifiedWebhook:
    """Verify WooCommerce X-WC-Webhook-Signature over the exact raw request bytes."""
    return _verify_provider_hmac(
        raw_body=raw_body, headers=headers, secret=secret,
        signature_header="X-WC-Webhook-Signature",
        identity_header="X-WC-Webhook-Delivery-ID", provider="WooCommerce",
    )


def verify_standard_webhook(
    *,
    raw_body: bytes,
    headers: Mapping[str, str],
    secret: str,
    now_epoch: int | None = None,
    tolerance_seconds: int = 300,
) -> VerifiedWebhook:
    """Verify Standard Webhooks v1 signature before any payload parsing.

    secret is the provider's whsec_ secret. Signed content is
    webhook-id.webhook-timestamp.raw-body; signatures use v1,base64(HMAC-SHA256).
    """
    if not secret.startswith("whsec_"):
        raise WebhookVerificationError("Webhook secret must use the whsec_ format.")
    if tolerance_seconds <= 0:
        raise WebhookVerificationError("Timestamp tolerance must be positive.")

    webhook_id = _header(headers, "webhook-id")
    timestamp_text = _header(headers, "webhook-timestamp")
    signatures = _header(headers, "webhook-signature")

    try:
        timestamp = int(timestamp_text)
    except ValueError as exc:
        raise WebhookVerificationError("Webhook timestamp is not an integer.") from exc

    current = int(time.time()) if now_epoch is None else now_epoch
    if abs(current - timestamp) > tolerance_seconds:
        raise WebhookVerificationError("Webhook timestamp is outside the allowed tolerance.")

    try:
        key = base64.b64decode(secret.removeprefix("whsec_"), validate=True)
    except (ValueError, base64.binascii.Error) as exc:
        raise WebhookVerificationError("Webhook secret is not valid base64.") from exc

    signed_content = webhook_id.encode("utf-8") + b"." + timestamp_text.encode("ascii") + b"." + raw_body
    expected = base64.b64encode(hmac.new(key, signed_content, hashlib.sha256).digest()).decode("ascii")
    candidates = [part.strip() for part in signatures.split() if part.strip()]
    if not any(
        candidate.startswith("v1,") and hmac.compare_digest(candidate[3:], expected)
        for candidate in candidates
    ):
        raise WebhookVerificationError("Webhook signature is invalid.")

    return VerifiedWebhook(
        webhook_id=webhook_id,
        timestamp=timestamp,
        raw_body=raw_body,
        body_sha256=hashlib.sha256(raw_body).hexdigest(),
    )
