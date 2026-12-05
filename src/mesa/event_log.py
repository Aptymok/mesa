"""Canonical event hashing and atomic append to a DynamoDB single-table log."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

from mesa.contracts import OperationEvent


class AppendConflict(RuntimeError):
    """The operation head changed or the event identifier conflicts with stored data."""


@dataclass(frozen=True, slots=True)
class AppendResult:
    event_hash: str
    duplicate: bool


def _json_default(value: Any) -> str:
    if isinstance(value, (datetime,)):
        return value.astimezone(timezone.utc).isoformat()
    if isinstance(value, Decimal):
        return format(value, "f")
    raise TypeError(f"Unsupported event payload value: {type(value).__name__}")


def canonical_event_bytes(event: OperationEvent, previous_hash: str | None) -> bytes:
    """Canonical representation excludes event_hash to avoid self-reference."""
    body = {
        "event_id": event.event_id,
        "operation_id": event.operation_id,
        "event_type": event.event_type,
        "epistemic_status": event.epistemic_status.value,
        "actor_id": event.actor_id,
        "source_reference": event.source_reference,
        "occurred_at": event.occurred_at.astimezone(timezone.utc).isoformat(),
        "payload": event.payload,
        "previous_event_hash": previous_hash,
    }
    return json.dumps(
        body, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
        default=_json_default, allow_nan=False,
    ).encode("utf-8")


def calculate_event_hash(event: OperationEvent, previous_hash: str | None) -> str:
    return hashlib.sha256(canonical_event_bytes(event, previous_hash)).hexdigest()


def append_dynamodb_event(
    *,
    client: Any,
    table_name: str,
    event: OperationEvent,
    expected_previous_hash: str | None,
) -> AppendResult:
    """Atomically append an event and advance its operation head.

    Table key schema: partition key operation_id (S), sort key record_key (S).
    A repeated event_id with the same canonical hash is an acknowledged duplicate.
    A different event or stale head raises AppendConflict.
    """
    if not event.operation_id or not event.event_type:
        raise ValueError("operation_id and event_type are required")
    if expected_previous_hash != event.previous_event_hash:
        raise ValueError("event.previous_event_hash must equal expected_previous_hash")

    event_hash = calculate_event_hash(event, expected_previous_hash)
    event_key = f"EVENT#{event.event_id}"
    head_key = "HEAD"

    from boto3.dynamodb.types import TypeSerializer
    serializer = TypeSerializer()

    def av_map(values: dict[str, Any]) -> dict[str, Any]:
        return {key: serializer.serialize(value) for key, value in values.items()}

    item = {
        "operation_id": event.operation_id,
        "record_key": event_key,
        "event_id": event.event_id,
        "event_type": event.event_type,
        "epistemic_status": event.epistemic_status.value,
        "actor_id": event.actor_id or "",
        "source_reference": event.source_reference or "",
        "occurred_at": event.occurred_at.astimezone(timezone.utc).isoformat(),
        "payload_json": json.dumps(event.payload, sort_keys=True, separators=(",", ":"),
                                   ensure_ascii=False, default=_json_default, allow_nan=False),
        "previous_event_hash": expected_previous_hash or "",
        "event_hash": event_hash,
    }

    head_condition = "attribute_not_exists(head_hash)" if expected_previous_hash is None else "head_hash = :expected"
    expression_values = {} if expected_previous_hash is None else {":expected": {"S": expected_previous_hash}}

    try:
        client.transact_write_items(
            TransactItems=[
                {
                    "Update": {
                        "TableName": table_name,
                        "Key": av_map({"operation_id": event.operation_id, "record_key": head_key}),
                        "UpdateExpression": "SET head_hash = :new_hash, last_event_id = :event_id",
                        "ConditionExpression": head_condition,
                        "ExpressionAttributeValues": {
                            **expression_values,
                            ":new_hash": {"S": event_hash},
                            ":event_id": {"S": event.event_id},
                        },
                    }
                },
                {
                    "Put": {
                        "TableName": table_name,
                        "Item": av_map(item),
                        "ConditionExpression": "attribute_not_exists(operation_id) AND attribute_not_exists(record_key)",
                    }
                },
            ]
        )
        return AppendResult(event_hash=event_hash, duplicate=False)
    except client.exceptions.TransactionCanceledException as exc:
        existing = client.get_item(
            TableName=table_name,
            Key=av_map({"operation_id": event.operation_id, "record_key": event_key}),
            ConsistentRead=True,
        ).get("Item")
        if existing and existing.get("event_hash", {}).get("S") == event_hash:
            return AppendResult(event_hash=event_hash, duplicate=True)
        raise AppendConflict("Event append was not accepted: duplicate ID or stale operation head.") from exc
