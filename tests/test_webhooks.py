import base64
import hashlib
import hmac

import pytest

from mesa.webhooks import (
    WebhookVerificationError,
    api_gateway_raw_body,
    verify_standard_webhook,
    verify_shopify_webhook,
    verify_woocommerce_webhook,
)


def signed_headers(body: bytes, *, secret_bytes: bytes, timestamp: int = 1_800_000_000):
    webhook_id = "evt_123"
    timestamp_text = str(timestamp)
    signed = webhook_id.encode() + b"." + timestamp_text.encode() + b"." + body
    signature = base64.b64encode(hmac.new(secret_bytes, signed, hashlib.sha256).digest()).decode()
    return {
        "webhook-id": webhook_id,
        "webhook-timestamp": timestamp_text,
        "webhook-signature": f"v1,{signature}",
    }


def test_verifies_exact_raw_body():
    body = b'{ "amount": 125, "currency":"MXN" }'
    secret_bytes = b"test-secret-material"
    secret = "whsec_" + base64.b64encode(secret_bytes).decode()
    headers = signed_headers(body, secret_bytes=secret_bytes)
    verified = verify_standard_webhook(
        raw_body=body, headers=headers, secret=secret, now_epoch=1_800_000_000
    )
    assert verified.raw_body == body
    assert verified.body_sha256 == hashlib.sha256(body).hexdigest()


def test_rejects_body_modified_after_signing():
    body = b'{"amount":125}'
    secret_bytes = b"test-secret-material"
    secret = "whsec_" + base64.b64encode(secret_bytes).decode()
    headers = signed_headers(body, secret_bytes=secret_bytes)
    with pytest.raises(WebhookVerificationError):
        verify_standard_webhook(
            raw_body=b'{"amount": 125}', headers=headers, secret=secret,
            now_epoch=1_800_000_000
        )


def test_rejects_stale_timestamp():
    body = b'{}'
    secret_bytes = b"test-secret-material"
    secret = "whsec_" + base64.b64encode(secret_bytes).decode()
    headers = signed_headers(body, secret_bytes=secret_bytes, timestamp=1_700_000_000)
    with pytest.raises(WebhookVerificationError):
        verify_standard_webhook(
            raw_body=body, headers=headers, secret=secret, now_epoch=1_800_000_000
        )


def test_api_gateway_base64_decodes_original_bytes():
    original = b'{ "signed": true }'
    recovered = api_gateway_raw_body({
        "body": base64.b64encode(original).decode(),
        "isBase64Encoded": True,
    })
    assert recovered == original


@pytest.mark.parametrize("verifier,signature_header,identity_header", [
    (verify_shopify_webhook, "X-Shopify-Hmac-Sha256", "X-Shopify-Webhook-Id"),
    (verify_woocommerce_webhook, "X-WC-Webhook-Signature", "X-WC-Webhook-Delivery-ID"),
])
def test_verifies_commerce_provider_hmac_over_exact_raw_body(verifier, signature_header, identity_header):
    body = b'{ "id": 12, "status": "completed" }'
    secret = "provider-webhook-secret"
    signature = base64.b64encode(hmac.new(secret.encode(), body, hashlib.sha256).digest()).decode()
    result = verifier(raw_body=body, headers={
        signature_header: signature, identity_header: "delivery-123",
    }, secret=secret)
    assert result.webhook_id == "delivery-123"
    assert result.body_sha256 == hashlib.sha256(body).hexdigest()


def test_rejects_invalid_commerce_provider_hmac():
    with pytest.raises(WebhookVerificationError):
        verify_shopify_webhook(
            raw_body=b'{"id":12}',
            headers={"X-Shopify-Hmac-Sha256": "invalid", "X-Shopify-Webhook-Id": "delivery"},
            secret="secret",
        )
