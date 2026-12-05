"""Authenticated creation of buyer operations with an atomic initial evidence record."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Mapping
from uuid import uuid4

from mesa.contracts import EpistemicStatus, OperationEvent
from mesa.event_log import calculate_event_hash


class OperationInputError(ValueError):
    """The buyer request is incomplete or outside the supported contract."""


class OperationCreationConflict(RuntimeError):
    """The operation identifier already exists or its atomic write was rejected."""


def _string(value: Any, field: str, *, maximum: int) -> str:
    if not isinstance(value, str):
        raise OperationInputError(f"{field} must be a string.")
    normalized = " ".join(value.split())
    if not normalized or len(normalized) > maximum:
        raise OperationInputError(f"{field} must contain 1 to {maximum} characters.")
    return normalized


def create_buyer_operation(
    *,
    client: Any,
    table_name: str,
    buyer_id: str,
    request: Mapping[str, Any],
    operation_id: str | None = None,
    now: datetime | None = None,
) -> dict[str, str]:
    """Create STATE, HEAD and REQUEST_CREATED event in one DynamoDB transaction.

    The request is buyer-declared. It is not an offer, stock observation, order,
    payment authorization, or merchant commitment.
    """
    if not isinstance(request, Mapping):
        raise OperationInputError("Request body must be a JSON object.")
    item_query = _string(request.get("item_query"), "item_query", maximum=240)
    quantity = request.get("quantity")
    if not isinstance(quantity, int) or isinstance(quantity, bool) or not 1 <= quantity <= 10000:
        raise OperationInputError("quantity must be an integer from 1 to 10000.")
    currency = _string(request.get("currency"), "currency", maximum=3).upper()
    if len(currency) != 3 or not currency.isalpha():
        raise OperationInputError("currency must be a three-letter code.")
    notes_value = request.get("notes", "")
    if notes_value is None:
        notes_value = ""
    if not isinstance(notes_value, str) or len(notes_value) > 1000:
        raise OperationInputError("notes must be a string of at most 1000 characters.")
    notes = " ".join(notes_value.split())
    identifier = operation_id or str(uuid4())
    instant = now or datetime.now(timezone.utc)
    if instant.tzinfo is None or instant.utcoffset() is None:
        raise OperationInputError("Creation timestamp must include a timezone.")
    created_at = instant.astimezone(timezone.utc).isoformat()

    event = OperationEvent(
        operation_id=identifier,
        event_type="REQUEST_CREATED",
        epistemic_status=EpistemicStatus.DECLARED,
        actor_id=buyer_id,
        source_reference="cognito:sub",
        occurred_at=instant.astimezone(timezone.utc),
        payload={
            "item_query": item_query,
            "quantity": quantity,
            "currency": currency,
            "notes": notes,
        },
    )
    event_hash = calculate_event_hash(event, None)
    state_item = {
        "operation_id": {"S": identifier},
        "record_key": {"S": "STATE"},
        "buyer_id": {"S": buyer_id},
        "created_at": {"S": created_at},
        "request_item_query": {"S": item_query},
        "request_quantity": {"N": str(quantity)},
        "request_currency": {"S": currency},
        "request_notes": {"S": notes},
        "operation_status": {"S": "REQUESTED"},
        "payment_status": {"S": "NOT_READY"},
        "fulfillment_status": {"S": "HELD"},
        "epistemic_status": {"S": "DECLARED"},
    }
    head_item = {
        "operation_id": {"S": identifier},
        "record_key": {"S": "HEAD"},
        "head_hash": {"S": event_hash},
        "last_event_id": {"S": event.event_id},
    }
    event_item = {
        "operation_id": {"S": identifier},
        "record_key": {"S": f"EVENT#{event.event_id}"},
        "event_id": {"S": event.event_id},
        "event_type": {"S": event.event_type},
        "epistemic_status": {"S": event.epistemic_status.value},
        "actor_id": {"S": buyer_id},
        "source_reference": {"S": "cognito:sub"},
        "occurred_at": {"S": created_at},
        "payload_json": {"S": json.dumps(event.payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)},
        "previous_event_hash": {"S": ""},
        "event_hash": {"S": event_hash},
    }
    try:
        client.transact_write_items(
            TransactItems=[
                {"Put": {"TableName": table_name, "Item": state_item,
                         "ConditionExpression": "attribute_not_exists(operation_id) AND attribute_not_exists(record_key)"}},
                {"Put": {"TableName": table_name, "Item": head_item,
                         "ConditionExpression": "attribute_not_exists(operation_id) AND attribute_not_exists(record_key)"}},
                {"Put": {"TableName": table_name, "Item": event_item,
                         "ConditionExpression": "attribute_not_exists(operation_id) AND attribute_not_exists(record_key)"}},
            ]
        )
    except Exception as exc:
        raise OperationCreationConflict("Operation creation was not durably committed.") from exc
    return {
        "operation_id": identifier,
        "event_id": event.event_id,
        "event_hash": event_hash,
        "created_at": created_at,
        "status": "REQUESTED",
        "epistemic_status": "DECLARED",
    }
