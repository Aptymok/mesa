"""Durable receipt ledger for signed Pey webhook deliveries."""
from __future__ import annotations

from datetime import datetime, timezone
import json
from typing import Any, Mapping


class WebhookReceiptConflict(RuntimeError):
    """A provider webhook ID was reused with different signed content."""



def get_webhook_receipt_classification(
    *,
    client: Any,
    table_name: str,
    partition_id: str,
    webhook_id: str,
    body_sha256: str,
) -> str | None:
    """Return a previously durable classification, or None for a new delivery."""
    key = {
        "operation_id": {"S": partition_id},
        "record_key": {"S": f"WEBHOOK#{webhook_id}"},
    }
    existing = client.get_item(TableName=table_name, Key=key, ConsistentRead=True).get("Item")
    if not existing:
        return None
    if existing.get("body_sha256", {}).get("S") != body_sha256:
        raise WebhookReceiptConflict("Webhook ID already exists with different signed content.")
    classification = existing.get("classification", {}).get("S")
    if not isinstance(classification, str) or not classification:
        raise WebhookReceiptConflict("Previously stored webhook receipt has no classification.")
    return classification


def persist_webhook_receipt(
    *,
    client: Any,
    table_name: str,
    partition_id: str,
    webhook_id: str,
    body_sha256: str,
    event_type: str,
    classification: str,
    details: Mapping[str, str] | None = None,
) -> bool:
    """Persist receipt before returning 2xx; return True for an already stored delivery."""
    if not all((partition_id, webhook_id, body_sha256, event_type, classification)):
        raise ValueError("Webhook receipt identity and classification are required.")

    key = {
        "operation_id": {"S": partition_id},
        "record_key": {"S": f"WEBHOOK#{webhook_id}"},
    }
    item = {
        **key,
        "webhook_id": {"S": webhook_id},
        "body_sha256": {"S": body_sha256},
        "event_type": {"S": event_type},
        "classification": {"S": classification},
        "received_at": {"S": datetime.now(timezone.utc).isoformat()},
        "epistemic_status": {"S": "OBSERVED"},
        "details_json": {"S": json.dumps(dict(details or {}), sort_keys=True, separators=(",", ":"))},
    }
    try:
        client.put_item(
            TableName=table_name,
            Item=item,
            ConditionExpression="attribute_not_exists(operation_id) AND attribute_not_exists(record_key)",
        )
        return False
    except client.exceptions.ConditionalCheckFailedException:
        existing = client.get_item(TableName=table_name, Key=key, ConsistentRead=True).get("Item")
        if existing and existing.get("body_sha256", {}).get("S") == body_sha256:
            return True
        raise WebhookReceiptConflict("Webhook ID already exists with different signed content.")
