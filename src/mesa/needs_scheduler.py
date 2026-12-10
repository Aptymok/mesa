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


def reconcile_pending_pey_payments(*, client: Any, secrets_client: Any, table_name: str,
                                    max_operations: int = 250) -> dict[str, Any]:
    """Rebuild bounded payment targets from persisted operation intents and use the existing payment authority."""
    import json
    from decimal import Decimal
    from mesa.pey_client import PeyClient
    from mesa.pey_reconciliation import PeyPaymentReconciler, PeyReconciliationTarget
    from mesa.payments import NormalizedPayment, record_verified_payment
    from mesa.contracts import Actor, EpistemicStatus
    from mesa.operation_state import transition_operation_state
    from mesa.passport_events import append_operation_event

    targets = []
    last_key = None
    while len(targets) < max_operations:
        request = {
            "TableName": table_name, "Limit": min(100, max_operations - len(targets)),
            "FilterExpression": "#record = :state AND payment_status IN (:pending, :paid) AND operation_status IN (:in_execution, :operation_paid) AND attribute_exists(expected_amount)",
            "ExpressionAttributeNames": {"#record": "record_key"},
            "ExpressionAttributeValues": {":state": {"S": "STATE"}, ":pending": {"S": "PENDING"},
                ":paid": {"S": "PAID"}, ":in_execution": {"S": "IN_EXECUTION"},
                ":operation_paid": {"S": "PAID"}},
        }
        if last_key:
            request["ExclusiveStartKey"] = last_key
        page = client.scan(**request)
        for item in page.get("Items", []):
            operation_id = item.get("operation_id", {}).get("S", "")
            merchant_id = item.get("merchant_id", {}).get("S", "")
            amount = item.get("expected_amount", {}).get("S", "")
            currency = item.get("expected_currency", {}).get("S", "")
            qr_id = item.get("expected_qr_id", {}).get("S", "")
            bank_account_id = item.get("merchant_bank_account_id", {}).get("S", "")
            if operation_id and merchant_id and amount and currency and bank_account_id:
                targets.append(PeyReconciliationTarget(
                    operation_id=operation_id, merchant_id=merchant_id,
                    qr_id=qr_id or None, expected_amount=amount, currency=currency,
                    bank_account_id=bank_account_id or None))
        last_key = page.get("LastEvaluatedKey")
        if not last_key:
            break

    def client_loader(merchant_id: str) -> PeyClient:
        # Prefer a merchant-owned credential. The hackathon integration key is
        # the shared fallback already provisioned as mesa/pey/api-key.
        try:
            secret = secrets_client.get_secret_value(
                SecretId=f"mesa/merchants/{merchant_id}/pey/primary")
            raw = secret.get("SecretString") or ""
            credentials = json.loads(raw) if raw.lstrip().startswith("{") else {}
            api_key = credentials.get("api_key") or credentials.get("access_token")
        except Exception as secret_error:
            code = getattr(secret_error, "response", {}).get("Error", {}).get("Code")
            if code != "ResourceNotFoundException":
                raise
            api_key = None
        if not isinstance(api_key, str) or not api_key:
            global_secret_arn = __import__("os").environ.get("PEY_API_KEY_SECRET_ARN")
            if not global_secret_arn:
                raise RuntimeError("Shared Pey API key secret is not configured.")
            global_secret = secrets_client.get_secret_value(SecretId=global_secret_arn)
            api_key = global_secret.get("SecretString")
        if not isinstance(api_key, str) or not api_key:
            raise RuntimeError("Pey API key is missing.")
        return PeyClient(api_key)

    def append_event(**entry: Any) -> Any:
        return append_operation_event(dynamodb=client, table_name=table_name, **entry)

    def payment_recorder(target: Any, observed: Any) -> str:
        if observed.date_paid is None:
            raise RuntimeError("Pey read-back omitted provider payment timestamp.")
        payment = NormalizedPayment(
            transaction_id=observed.transaction_id, operation_id=target.operation_id,
            merchant_id=target.merchant_id, qr_id=target.qr_id or "",
            bank_account_id=target.bank_account_id or "",
            amount=Decimal(target.expected_amount), currency=observed.currency.upper(),
            status=observed.status.upper(), payment_method=observed.payment_method.upper(),
            observed_at=datetime.fromtimestamp(observed.date_paid, tz=timezone.utc),
            source_event_id=observed.transaction_id, epistemic_status=EpistemicStatus.OBSERVED,
        )
        result = record_verified_payment(client=client, table_name=table_name, payment=payment)
        if result.classification in {"PAYMENT_ACCEPTED", "DUPLICATE_ACCEPTED"}:
            current_state = client.get_item(TableName=table_name, Key={
                "operation_id": {"S": target.operation_id}, "record_key": {"S": "STATE"},
            }, ConsistentRead=True).get("Item") or {}
            if current_state.get("operation_status", {}).get("S") != "PAID":
                provider_actor = Actor(
                actor_id="pey:reconciliation", role="payment_provider",
                verified_at=datetime.now(timezone.utc), contact_reference="pey:individual-transaction-readback",
                identity_provider="provider:pey", roles=frozenset({"payment_provider"}),
            )
                transition_operation_state(
                    client=client, table_name=table_name, operation_id=target.operation_id,
                    actor=provider_actor, target_state="PAID",
                    evidence={"transaction_id": observed.transaction_id},
                )
            return result.classification
        return result.classification

    reconciler = PeyPaymentReconciler(
        dynamodb=client, table_name=table_name, client_loader=client_loader,
        append_event=append_event, payment_recorder=payment_recorder,
    )
    result = reconciler.reconcile(targets=targets, max_pages=10)
    return {"targets_considered": len(targets), **result}


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    """EventBridge entry point for deadline monitoring and verified Pey payment recovery."""
    import boto3
    import os

    table_name = os.environ["MESA_EVENTS_TABLE"]
    client = boto3.client("dynamodb")
    secrets_client = boto3.client("secretsmanager")
    deadlines = mark_expired_searches(client=client, table_name=table_name)
    payments = reconcile_pending_pey_payments(
        client=client, secrets_client=secrets_client, table_name=table_name)
    return {**deadlines, "pey_reconciliation": payments}
