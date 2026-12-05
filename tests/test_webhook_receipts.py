from mesa.webhook_receipts import WebhookReceiptConflict


def test_webhook_receipt_conflict_is_explicit():
    error = WebhookReceiptConflict("Webhook ID already exists with different signed content.")
    assert "different signed content" in str(error)
