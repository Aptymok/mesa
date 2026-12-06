"""Scheduled, evidence-backed expiry detection for RED need searches."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from mesa.contracts import EpistemicStatus, OperationEvent
from mesa.event_log import calculate_event_hash
from mesa.needs import _event_item


INDEX_NAME = "NeedSearchDeadlineIndex"
ACTIVE_PARTITION = "RED_ACTIVE"


def mark_expired_searches(
    *,
    client: Any,
    table_name: str,
    now: datetime | None = None,
    page_size: int = 100,
) -> dict[str, int]:
    """Mark due RED searches as expired and append a hash-linked system event.

    The GSI is a sparse index over RED searches only. Conditional writes make
    repeated scheduler invocations safe and prevent stale index reads from
    overwriting a human-submitted result or a reprioritization.
    """
    instant = now or datetime.now(timezone.utc)
    if instant.tzinfo is None or instant.utcoffset() is None:
        raise ValueError("Timestamp must include a timezone.")
    instant = instant.astimezone(timezone.utc)
    due_before = instant.isoformat()
    marked = 0
    skipped = 0
    last_key = None

    while True:
        request: dict[str, Any] = {
            "TableName": table_name,
            "IndexName": INDEX_NAME,
            "KeyConditionExpression": "search_due_partition = :active AND search_deadline_at <= :now",
            "ExpressionAttributeValues": {
                ":active": {"S": ACTIVE_PARTITION},
                ":now": {"S": due_before},
            },
            "Limit": page_size,
        }
        if last_key:
            request["ExclusiveStartKey"] = last_key
        response = client.query(**request)
        for state in response.get("Items", []):
            partition = state["operation_id"]["S"]
            need_id = state["need_id"]["S"]
            head = client.get_item(
                TableName=table_name,
                Key={"operation_id": {"S": partition}, "record_key": {"S": "NEED_HEAD"}},
                ConsistentRead=True,
            ).get("Item")
            previous_hash = head.get("head_hash", {}).get("S") if head else None
            if not previous_hash:
                raise RuntimeError(f"Need {need_id} has no valid evidence head.")

            deadline = state["search_deadline_at"]["S"]
            event = OperationEvent(
                operation_id=partition,
                event_type="NEED_SEARCH_DEADLINE_EXPIRED",
                epistemic_status=EpistemicStatus.DERIVED,
                actor_id="mesa-system:deadline-monitor",
                source_reference="aws:eventbridge:mesa-red-search-deadline-monitor",
                occurred_at=instant,
                payload={
                    "need_id": need_id,
                    "search_deadline_at": deadline,
                    "detected_at": instant.isoformat(),
                    "search_sla_status": "BREACHED",
                },
                previous_event_hash=previous_hash,
            )
            event_hash = calculate_event_hash(event, previous_hash)
            try:
                client.transact_write_items(TransactItems=[
                    {"Update": {
                        "TableName": table_name,
                        "Key": {"operation_id": {"S": partition}, "record_key": {"S": "NEED_STATE"}},
                        "UpdateExpression": "SET search_status = :expired, search_sla_status = :breached, search_expired_at = :expired_at, search_due_partition = :expired_partition, updated_at = :updated",
                        "ConditionExpression": "search_status = :in_progress AND search_due_partition = :active AND search_deadline_at <= :now",
                        "ExpressionAttributeValues": {
                            ":expired": {"S": "EXPIRED"},
                            ":breached": {"S": "BREACHED"},
                            ":expired_at": {"S": instant.isoformat()},
                            ":expired_partition": {"S": "RED_EXPIRED"},
                            ":updated": {"S": instant.isoformat()},
                            ":in_progress": {"S": "IN_PROGRESS"},
                            ":active": {"S": ACTIVE_PARTITION},
                            ":now": {"S": due_before},
                        },
                    }},
                    {"Update": {
                        "TableName": table_name,
                        "Key": {"operation_id": {"S": partition}, "record_key": {"S": "NEED_HEAD"}},
                        "UpdateExpression": "SET head_hash = :new_hash, last_event_id = :event_id",
                        "ConditionExpression": "head_hash = :previous",
                        "ExpressionAttributeValues": {
                            ":new_hash": {"S": event_hash},
                            ":event_id": {"S": event.event_id},
                            ":previous": {"S": previous_hash},
                        },
                    }},
                    {"Put": {
                        "TableName": table_name,
                        "Item": _event_item(event, event_hash),
                        "ConditionExpression": "attribute_not_exists(operation_id) AND attribute_not_exists(record_key)",
                    }},
                ])
                marked += 1
            except Exception as exc:
                if exc.__class__.__name__ == "TransactionCanceledException":
                    skipped += 1
                    continue
                raise

        last_key = response.get("LastEvaluatedKey")
        if not last_key:
            break

    return {"marked_expired": marked, "skipped_stale": skipped}


def handler(event: dict[str, Any], context: Any) -> dict[str, int]:
    """EventBridge entry point; only the scheduled rule can invoke this Lambda."""
    import boto3
    import os

    table_name = os.environ["MESA_EVENTS_TABLE"]
    client = boto3.client("dynamodb")
    return mark_expired_searches(client=client, table_name=table_name)
