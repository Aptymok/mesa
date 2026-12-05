"""Merchant-confirmed offers grounded in persisted provider observations."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Mapping
from uuid import uuid5, NAMESPACE_URL


from mesa.contracts import EpistemicStatus, OperationEvent
from mesa.event_log import calculate_event_hash
from mesa.passport import build_operation_passport


class MerchantOfferError(ValueError):
    """A merchant offer is invalid or lacks a traceable catalog observation."""


def create_merchant_offer(
    *,
    client: Any,
    table_name: str,
    merchant_owner: Any,
    operation_id: str,
    request: Mapping[str, Any],
    now: datetime | None = None,
) -> dict[str, str]:
    """Persist a merchant owner's explicit offer and its event atomically.

    A catalog match alone is never promoted to an offer. The source observation
    must already exist in a valid, persisted operation event chain.
    """
    instant = now or datetime.now(timezone.utc)
    if not merchant_owner.has_role("merchant_owner") or not merchant_owner.organization_id:
        raise MerchantOfferError("An authenticated merchant owner is required.")
    if not operation_id.strip() or not isinstance(request, Mapping):
        raise MerchantOfferError("Operation and offer details are required.")

    idempotency_key = request.get("idempotency_key")
    source_reference = request.get("source_reference")
    description = request.get("description")
    amount_value = request.get("amount")
    currency = request.get("currency")
    quantity = request.get("quantity")
    expires_text = request.get("expires_at")
    if not all(isinstance(v, str) and v.strip() for v in
               (idempotency_key, source_reference, description, amount_value, currency, expires_text)):
        raise MerchantOfferError("Source, description, amount, currency, and expiry are required.")
    if len(description.strip()) > 500 or len(currency) != 3 or not currency.isalpha():
        raise MerchantOfferError("Description or currency is invalid.")
    if not isinstance(quantity, int) or isinstance(quantity, bool) or quantity <= 0:
        raise MerchantOfferError("Offer quantity must be a positive integer.")
    try:
        amount = Decimal(amount_value)
        expires_at = datetime.fromisoformat(expires_text)
    except (InvalidOperation, ValueError) as exc:
        raise MerchantOfferError("Amount or expiry is invalid.") from exc
    if not amount.is_finite() or amount <= 0:
        raise MerchantOfferError("Offer amount must be finite and positive.")
    if expires_at.utcoffset() is None or expires_at <= instant:
        raise MerchantOfferError("Offer expiry must be a future timezone-aware timestamp.")

    passport = build_operation_passport(
        client=client, table_name=table_name, operation_id=operation_id
    )
    if passport["event_chain_status"] != "VALID":
        raise MerchantOfferError("The operation evidence chain must be valid before an offer is accepted.")
    state = passport["state"]
    if state.get("epistemic_status") == "NOT_OBSERVED":
        raise MerchantOfferError("The buyer operation does not exist.")
    if currency.upper() != state.get("request_currency", "").upper():
        raise MerchantOfferError("Offer currency must match the buyer request.")
    if quantity != int(state.get("request_quantity", "0")):
        raise MerchantOfferError("Offer quantity must match the buyer request.")

    observation = None
    for event in passport["events"]:
        if event["event_type"] != "CATALOG_OBSERVATIONS":
            continue
        for item in event["payload"].get("items", []):
            if item.get("source_reference") == source_reference:
                observation = item
                break
        if observation:
            break
    if not observation:
        raise MerchantOfferError("The referenced catalog observation is not persisted for this operation.")
    if observation.get("merchant_id") != merchant_owner.organization_id:
        raise MerchantOfferError("The catalog observation belongs to a different merchant.")
    if observation.get("currency", "").upper() != currency.upper():
        raise MerchantOfferError("Offer currency differs from the observed catalog currency.")
    if not observation.get("price_amount"):
        raise MerchantOfferError("The source observation has no provider-reported price.")

    offer_id = str(uuid5(
        NAMESPACE_URL,
        f"mesa:offer:{operation_id}:{merchant_owner.organization_id}:{idempotency_key.strip()}",
    ))
    existing_offer = client.get_item(
        TableName=table_name,
        Key={"operation_id": {"S": operation_id}, "record_key": {"S": f"OFFER#{offer_id}"}},
        ConsistentRead=True,
    ).get("Item")
    if existing_offer:
        expected = {
            "source_reference": source_reference,
            "description": description.strip(),
            "quantity": str(quantity),
            "amount": format(amount, "f"),
            "currency": currency.upper(),
            "expires_at": expires_at.astimezone(timezone.utc).isoformat(),
        }
        actual = {
            "source_reference": existing_offer.get("source_reference", {}).get("S"),
            "description": existing_offer.get("description", {}).get("S"),
            "quantity": existing_offer.get("quantity", {}).get("N"),
            "amount": existing_offer.get("amount", {}).get("S"),
            "currency": existing_offer.get("currency", {}).get("S"),
            "expires_at": existing_offer.get("expires_at", {}).get("S"),
        }
        if actual != expected:
            raise MerchantOfferError("The idempotency key was already used for different offer details.")
        return {
            "offer_id": offer_id,
            "operation_id": operation_id,
            "merchant_id": merchant_owner.organization_id,
            "amount": actual["amount"],
            "currency": actual["currency"],
            "quantity": actual["quantity"],
            "status": existing_offer.get("offer_status", {}).get("S", ""),
            "event_id": existing_offer.get("event_id", {}).get("S", ""),
            "event_hash": existing_offer.get("event_hash", {}).get("S", ""),
            "expires_at": actual["expires_at"],
            "epistemic_status": existing_offer.get("epistemic_status", {}).get("S", ""),
        }
    created_at = instant.astimezone(timezone.utc)
    expires_at = expires_at.astimezone(timezone.utc)
    head_response = client.get_item(
        TableName=table_name,
        Key={"operation_id": {"S": operation_id}, "record_key": {"S": "HEAD"}},
        ConsistentRead=True,
    ).get("Item")
    previous_hash = head_response.get("head_hash", {}).get("S") if head_response else None
    if not previous_hash:
        raise MerchantOfferError("Operation event head is missing.")

    payload = {
        "offer_id": offer_id,
        "idempotency_key": idempotency_key.strip(),
        "merchant_id": merchant_owner.organization_id,
        "source_reference": source_reference,
        "description": description.strip(),
        "quantity": quantity,
        "amount": format(amount, "f"),
        "currency": currency.upper(),
        "observed_catalog_price": observation["price_amount"],
        "catalog_observed_at": observation["observed_at"],
        "created_at": created_at.isoformat(),
        "expires_at": expires_at.isoformat(),
    }
    event = OperationEvent(
        operation_id=operation_id,
        event_type="MERCHANT_OFFER_CONFIRMED",
        epistemic_status=EpistemicStatus.DECLARED,
        actor_id=merchant_owner.actor_id,
        source_reference="cognito:sub",
        occurred_at=created_at,
        payload=payload,
        previous_event_hash=previous_hash,
    )
    event_hash = calculate_event_hash(event, previous_hash)
    from boto3.dynamodb.types import TypeSerializer
    serializer = TypeSerializer()

    def av(values: dict[str, Any]) -> dict[str, Any]:
        return {key: serializer.serialize(value) for key, value in values.items()}

    event_item = {
        "operation_id": operation_id,
        "record_key": f"EVENT#{event.event_id}",
        "event_id": event.event_id,
        "event_type": event.event_type,
        "epistemic_status": event.epistemic_status.value,
        "actor_id": merchant_owner.actor_id,
        "source_reference": "cognito:sub",
        "occurred_at": created_at.isoformat(),
        "payload_json": json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False),
        "previous_event_hash": previous_hash,
        "event_hash": event_hash,
    }
    offer_item = {
        "operation_id": operation_id,
        "record_key": f"OFFER#{offer_id}",
        **payload,
        "offer_status": "CONFIRMED_BY_MERCHANT",
        "merchant_owner_actor_id": merchant_owner.actor_id,
        "epistemic_status": "DECLARED",
        "event_id": event.event_id,
        "event_hash": event_hash,
    }
    try:
        client.transact_write_items(
            TransactItems=[
                {
                    "Update": {
                        "TableName": table_name,
                        "Key": av({"operation_id": operation_id, "record_key": "HEAD"}),
                        "UpdateExpression": "SET head_hash = :new_hash, last_event_id = :event_id",
                        "ConditionExpression": "head_hash = :previous_hash",
                        "ExpressionAttributeValues": {
                            ":new_hash": {"S": event_hash},
                            ":event_id": {"S": event.event_id},
                            ":previous_hash": {"S": previous_hash},
                        },
                    }
                },
                {
                    "Put": {
                        "TableName": table_name,
                        "Item": av(event_item),
                        "ConditionExpression": "attribute_not_exists(operation_id) AND attribute_not_exists(record_key)",
                    }
                },
                {
                    "Put": {
                        "TableName": table_name,
                        "Item": av(offer_item),
                        "ConditionExpression": "attribute_not_exists(operation_id) AND attribute_not_exists(record_key)",
                    }
                },
            ]
        )
    except Exception as exc:
        raise MerchantOfferError("The offer was not durably committed; reload the operation before retrying.") from exc

    return {
        "offer_id": offer_id,
        "operation_id": operation_id,
        "merchant_id": merchant_owner.organization_id,
        "amount": format(amount, "f"),
        "currency": currency.upper(),
        "quantity": str(quantity),
        "status": "CONFIRMED_BY_MERCHANT",
        "event_id": event.event_id,
        "event_hash": event_hash,
        "expires_at": expires_at.isoformat(),
        "epistemic_status": "DECLARED",
    }
