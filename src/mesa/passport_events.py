"""Append operation-scoped subsystem traces to the canonical SHA-256 event chain."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Mapping
from uuid import uuid4

from mesa.contracts import EpistemicStatus, OperationEvent
from mesa.event_log import append_dynamodb_event


def append_operation_event(*, dynamodb: Any, table_name: str, operation_id: str,
                          event_type: str, actor_id: str,
                          payload: Mapping[str, Any],
                          epistemic_status: EpistemicStatus = EpistemicStatus.OBSERVED,
                          source_reference: str | None = None) -> dict[str, Any]:
    head = dynamodb.get_item(
        TableName=table_name,
        Key={"operation_id": {"S": operation_id}, "record_key": {"S": "HEAD"}},
        ConsistentRead=True,
    ).get("Item")
    if not head or not head.get("head_hash", {}).get("S"):
        raise RuntimeError("Operation event chain has no persisted HEAD; refusing unchained trace.")
    previous = head["head_hash"]["S"]
    event = OperationEvent(
        event_id=str(uuid4()), operation_id=operation_id, event_type=event_type,
        epistemic_status=epistemic_status, actor_id=actor_id,
        source_reference=source_reference, occurred_at=datetime.now(timezone.utc),
        payload=dict(payload), previous_event_hash=previous,
    )
    result = append_dynamodb_event(client=dynamodb, table_name=table_name,
                                   event=event, expected_previous_hash=previous)
    return {"event_id": event.event_id, "event_hash": result.event_hash,
            "duplicate": result.duplicate}
