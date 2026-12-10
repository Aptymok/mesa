"""Provider webhook processing with per-merchant secrets, durable receipts and read-back."""
from __future__ import annotations

import json
import re
from typing import Any, Callable, Mapping

from mesa.commerce_writes import CommerceOrderAdapter
from mesa.webhook_receipts import (
    get_webhook_receipt_classification, persist_webhook_receipt,
)
from mesa.webhooks import verify_shopify_webhook, verify_woocommerce_webhook


class CommerceWebhookError(RuntimeError):
    pass


class CommerceWebhookProcessor:
    def __init__(self, *, dynamodb: Any, table_name: str,
                 secret_loader: Callable[[str, str], str],
                 adapter_loader: Callable[[str, str], CommerceOrderAdapter],
                 append_event: Callable[..., Any]):
        self.db, self.table = dynamodb, table_name
        self.secret_loader, self.adapter_loader = secret_loader, adapter_loader
        self.append_event = append_event

    @staticmethod
    def _operation_reference(provider: str, payload: Mapping[str, Any]) -> str:
        metadata = payload.get("metafields") or payload.get("meta_data") or []
        if isinstance(metadata, list):
            for entry in metadata:
                if isinstance(entry, dict) and str(entry.get("key", "")).lower() in {
                    "mesa_operation_id", "_mesa_operation_id"
                }:
                    value = entry.get("value")
                    if isinstance(value, str) and value.strip():
                        return value.strip()
        note = payload.get("note") if provider == "shopify" else payload.get("customer_note")
        if isinstance(note, str):
            match = re.search(r"(?:MESA operation|MESA operation ID)\s+([A-Za-z0-9_-]{1,128})", note)
            if match:
                return match.group(1)
        raise CommerceWebhookError("Webhook does not contain a verifiable MESA operation reference.")

    def process(self, *, provider: str, merchant_id: str, raw_body: bytes,
                headers: Mapping[str, str]) -> dict[str, Any]:
        provider = provider.lower()
        if provider not in {"shopify", "woocommerce"} or not merchant_id:
            raise CommerceWebhookError("Supported provider and merchant identity are required.")
        secret = self.secret_loader(merchant_id, provider)
        verifier = verify_shopify_webhook if provider == "shopify" else verify_woocommerce_webhook
        verified = verifier(raw_body=raw_body, headers=headers, secret=secret)
        try:
            payload = json.loads(raw_body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise CommerceWebhookError("Signed commerce webhook body is not valid JSON.") from exc
        if not isinstance(payload, dict) or not payload.get("id"):
            raise CommerceWebhookError("Signed commerce webhook has no order identity.")
        operation_id = self._operation_reference(provider, payload)
        state = self.db.get_item(TableName=self.table, Key={
            "operation_id": {"S": operation_id}, "record_key": {"S": "STATE"},
        }, ConsistentRead=True).get("Item")
        if not state or state.get("merchant_id", {}).get("S") != merchant_id:
            raise CommerceWebhookError("Webhook operation does not belong to the registered merchant.")
        receipt_id = provider + ":" + merchant_id + ":" + verified.webhook_id
        previous = get_webhook_receipt_classification(
            client=self.db, table_name=self.table, partition_id=operation_id,
            webhook_id=receipt_id, body_sha256=verified.body_sha256,
        )
        if previous == "READBACK_VERIFIED":
            return {"status": "DUPLICATE_VERIFIED", "operation_id": operation_id}
        persist_webhook_receipt(
            client=self.db, table_name=self.table, partition_id=operation_id,
            webhook_id=receipt_id, body_sha256=verified.body_sha256,
            event_type=str(headers.get("X-Shopify-Topic") or headers.get("X-WC-Webhook-Topic") or "ORDER_UPDATED"),
            classification="PENDING_READBACK",
            details={"provider": provider, "merchant_id": merchant_id,
                     "external_order_id": str(payload["id"])},
        )
        adapter = self.adapter_loader(merchant_id, provider)
        observed = adapter.get_fulfillment_status(str(payload["id"]))
        if observed.external_order_id != str(payload["id"]):
            raise CommerceWebhookError("Provider read-back returned a different external order identity.")
        self.db.update_item(TableName=self.table, Key={
            "operation_id": {"S": operation_id}, "record_key": {"S": "WEBHOOK#" + receipt_id},
        }, UpdateExpression="SET classification = :verified, readback_status = :status, readback_source = :source, readback_at = :at",
           ExpressionAttributeValues={
               ":verified": {"S": "READBACK_VERIFIED"},
               ":status": {"S": observed.fulfillment_status},
               ":source": {"S": observed.source_reference},
               ":at": {"S": observed.observed_at},
           })
        self.append_event(operation_id=operation_id, event_type="COMMERCE_WEBHOOK_READBACK_VERIFIED",
            actor_id="provider:" + provider, payload={
                "merchant_id": merchant_id, "webhook_id": verified.webhook_id,
                "body_sha256": verified.body_sha256, "external_order_id": observed.external_order_id,
                "provider_status": observed.provider_status,
                "fulfillment_status": observed.fulfillment_status,
                "readback_source": observed.source_reference,
                "observed_at": observed.observed_at, "epistemic_status": "OBSERVED",
            })
        return {"status": "READBACK_VERIFIED", "operation_id": operation_id,
                "external_order_id": observed.external_order_id,
                "fulfillment_status": observed.fulfillment_status}
