"""Human-governed business needs and criticality transitions.

Agents may recommend work, but only an authenticated human participant can
create a need, change its criticality, or declare it complete. Completion
requires a durable evidence reference.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Mapping
from uuid import uuid4

from mesa.contracts import Actor, EpistemicStatus, OperationEvent
from mesa.event_log import calculate_event_hash


CRITICALITIES = frozenset({"RED", "ORANGE", "YELLOW"})
TERMINAL_STATUS = "COMPLETED"


class NeedError(ValueError):
    """A need request or state transition is invalid."""


def _clean(value: Any, field: str, maximum: int) -> str:
    if not isinstance(value, str):
        raise NeedError(f"{field} must be text.")
    result = " ".join(value.split())
    if not result or len(result) > maximum:
        raise NeedError(f"{field} must contain 1 to {maximum} characters.")
    return result


def _assert_need_owner(state: Mapping[str, Any], actor: Actor) -> tuple[str, str]:
    """Bind mutations to the role and organization that originally declared the need."""
    if state.get("created_by", {}).get("S") != actor.actor_id:
        raise NeedError("Only the human who owns this need may change it.")
    owner_role = state.get("owner_role", {}).get("S")
    owner_organization_id = state.get("owner_organization_id", {}).get("S", "")
    if owner_role not in {"buyer", "merchant_owner"} or not actor.has_role(owner_role):
        raise NeedError("The account does not hold the role that owns this need.")
    if owner_role == "merchant_owner" and (
        not actor.organization_id or actor.organization_id != owner_organization_id
    ):
        raise NeedError("The need belongs to a different merchant organization.")
    if owner_role == "buyer" and owner_organization_id:
        raise NeedError("Buyer-owned need has an invalid organization binding.")
    return owner_role, owner_organization_id


def _event_item(event: OperationEvent, event_hash: str) -> dict[str, Any]:
    return {
        "operation_id": {"S": event.operation_id},
        "record_key": {"S": f"EVENT#{event.event_id}"},
        "event_id": {"S": event.event_id},
        "event_type": {"S": event.event_type},
        "epistemic_status": {"S": event.epistemic_status.value},
        "actor_id": {"S": event.actor_id},
        "source_reference": {"S": event.source_reference},
        "occurred_at": {"S": event.occurred_at.isoformat()},
        "payload_json": {"S": json.dumps(event.payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)},
        "previous_event_hash": {"S": event.previous_event_hash or ""},
        "event_hash": {"S": event_hash},
    }


def create_need(
    *,
    client: Any,
    table_name: str,
    actor: Actor,
    description: str,
    quantity: int,
    unit: str,
    criticality: str,
    needed_by: str | None = None,
    currency: str | None = None,
    maximum_unit_price: str | None = None,
    preferences: str | None = None,
    preference_mode: str = "PREFERRED",
    now: datetime | None = None,
) -> dict[str, str]:
    """Create a human-declared need; agents cannot act as the declaring actor."""
    if not (actor.has_role("buyer") or actor.has_role("merchant_owner")) or actor.identity_provider != "cognito":
        raise NeedError("An authenticated human buyer or merchant owner is required.")
    description = _clean(description, "description", 500)
    unit = _clean(unit, "unit", 40)
    if not isinstance(quantity, int) or isinstance(quantity, bool) or not 1 <= quantity <= 100000:
        raise NeedError("quantity must be an integer from 1 to 100000.")
    if criticality not in CRITICALITIES:
        raise NeedError("criticality must be RED, ORANGE, or YELLOW.")
    if needed_by is not None:
        needed_by = _clean(needed_by, "needed_by", 80)
    if currency is not None:
        currency = _clean(currency, "currency", 3).upper()
        if len(currency) != 3 or not currency.isalpha():
            raise NeedError("currency must be a three-letter ISO-style code.")
    if preferences is not None:
        preferences = _clean(preferences, "preferences", 240)
    if preference_mode not in {"REQUIRED", "PREFERRED"}:
        raise NeedError("preference_mode must be REQUIRED or PREFERRED.")
    if maximum_unit_price is not None:
        if not isinstance(maximum_unit_price, str):
            raise NeedError("maximum_unit_price must be supplied as a decimal string.")
        if currency is None:
            raise NeedError("currency is required when maximum_unit_price is declared.")
        try:
            price_limit = Decimal(maximum_unit_price)
        except (InvalidOperation, TypeError):
            raise NeedError("maximum_unit_price must be a decimal amount.")
        if not price_limit.is_finite() or price_limit <= 0:
            raise NeedError("maximum_unit_price must be finite and positive.")
        maximum_unit_price = format(price_limit, "f")
    instant = now or datetime.now(timezone.utc)
    if instant.tzinfo is None or instant.utcoffset() is None:
        raise NeedError("Timestamp must include a timezone.")
    instant = instant.astimezone(timezone.utc)
    owner_organization_id = actor.organization_id if actor.role == "merchant_owner" else None
    need_id = str(uuid4())
    partition = f"NEED#{need_id}"
    event = OperationEvent(
        operation_id=partition,
        event_type="NEED_CREATED",
        epistemic_status=EpistemicStatus.DECLARED,
        actor_id=actor.actor_id,
        source_reference="cognito:sub",
        occurred_at=instant,
        payload={
            "description": description,
            "quantity": quantity,
            "unit": unit,
            "criticality": criticality,
            "coordination_lane": "URGENT_10_MIN" if criticality == "RED" else "EXPEDITED" if criticality == "ORANGE" else "SCHEDULED",
            "needed_by": needed_by,
            "currency": currency,
            "maximum_unit_price": maximum_unit_price,
            "preferences": preferences,
            "preference_mode": preference_mode,
            "owner_role": actor.role,
            "owner_organization_id": owner_organization_id,
        },
    )
    event_hash = calculate_event_hash(event, None)
    state = {
        "operation_id": {"S": partition},
        "record_key": {"S": "NEED_STATE"},
        "need_id": {"S": need_id},
        "created_by": {"S": actor.actor_id},
        "need_owner_actor_id": {"S": actor.actor_id},
        "owner_role": {"S": actor.role},
        "owner_organization_id": {"S": owner_organization_id or ""},
        "description": {"S": description},
        "quantity": {"N": str(quantity)},
        "unit": {"S": unit},
        "criticality": {"S": criticality},
        "coordination_lane": {"S": "URGENT_10_MIN" if criticality == "RED" else "EXPEDITED" if criticality == "ORANGE" else "SCHEDULED"},
        "need_status": {"S": "OPEN"},
        "needed_by": {"S": needed_by or ""},
        "created_at": {"S": instant.isoformat()},
        "search_started_at": {"S": instant.isoformat()},
        "search_status": {"S": "IN_PROGRESS"},
        "updated_at": {"S": instant.isoformat()},
    }
    if currency is not None:
        state["currency"] = {"S": currency}
    if maximum_unit_price is not None:
        state["maximum_unit_price"] = {"S": maximum_unit_price}
    if preferences is not None:
        state["preferences"] = {"S": preferences}
    state["preference_mode"] = {"S": preference_mode}
    if criticality == "RED":
        state["search_deadline_at"] = {"S": (instant + timedelta(minutes=10)).isoformat()}
        state["search_due_partition"] = {"S": "RED_ACTIVE"}
    linked_operation_id = None
    linked_operation_records = []
    if actor.role == "buyer" and actor.has_role("buyer") and currency:
        linked_operation_id = need_id
        operation_event = OperationEvent(
            operation_id=linked_operation_id,
            event_type="REQUEST_CREATED",
            epistemic_status=EpistemicStatus.DECLARED,
            actor_id=actor.actor_id,
            source_reference="cognito:sub",
            occurred_at=instant,
            payload={
                "item_query": description,
                "quantity": quantity,
                "currency": currency,
                "notes": "",
                "need_id": need_id,
                "criticality": criticality,
                "preferences": preferences,
                "preference_mode": preference_mode,
            },
        )
        request_hash = calculate_event_hash(operation_event, None)
        research_event = OperationEvent(
            operation_id=linked_operation_id,
            event_type="RESEARCH_STARTED",
            epistemic_status=EpistemicStatus.DERIVED,
            actor_id="mesa-system:need-linker",
            source_reference="mesa:needs.create",
            occurred_at=instant,
            payload={"need_id": need_id, "criticality": criticality,
                     "coordination_lane": "URGENT_10_MIN" if criticality == "RED" else "EXPEDITED" if criticality == "ORANGE" else "SCHEDULED"},
            previous_event_hash=request_hash,
        )
        operation_hash = calculate_event_hash(research_event, request_hash)
        operation_state = {
            "operation_id": {"S": linked_operation_id},
            "record_key": {"S": "STATE"},
            "buyer_id": {"S": actor.actor_id},
            "created_at": {"S": instant.isoformat()},
            "request_item_query": {"S": description},
            "request_quantity": {"N": str(quantity)},
            "request_currency": {"S": currency},
            "request_notes": {"S": ""},
            "operation_status": {"S": "IN_RESEARCH"},
            "payment_status": {"S": "NOT_READY"},
            "fulfillment_status": {"S": "HELD"},
            "epistemic_status": {"S": "DECLARED"},
            "need_id": {"S": need_id},
            "criticality": {"S": criticality},
        }
        operation_head = {
            "operation_id": {"S": linked_operation_id}, "record_key": {"S": "HEAD"},
            "head_hash": {"S": operation_hash}, "last_event_id": {"S": research_event.event_id},
        }
        linked_operation_records = [
            {"Put": {"TableName": table_name, "Item": operation_state,
                     "ConditionExpression": "attribute_not_exists(operation_id) AND attribute_not_exists(record_key)"}},
            {"Put": {"TableName": table_name, "Item": operation_head,
                     "ConditionExpression": "attribute_not_exists(operation_id) AND attribute_not_exists(record_key)"}},
            {"Put": {"TableName": table_name, "Item": _event_item(operation_event, request_hash),
                     "ConditionExpression": "attribute_not_exists(operation_id) AND attribute_not_exists(record_key)"}},
            {"Put": {"TableName": table_name, "Item": _event_item(research_event, operation_hash),
                     "ConditionExpression": "attribute_not_exists(operation_id) AND attribute_not_exists(record_key)"}},
        ]
        state["linked_operation_id"] = {"S": linked_operation_id}
        state["operation_link_status"] = {"S": "CREATED_ATOMICALLY"}
    else:
        state["operation_link_status"] = {"S": "NOT_LINKED"}
    head = {
        "operation_id": {"S": partition},
        "record_key": {"S": "NEED_HEAD"},
        "head_hash": {"S": event_hash},
        "last_event_id": {"S": event.event_id},
    }
    client.transact_write_items(TransactItems=[
        {"Put": {"TableName": table_name, "Item": state,
                 "ConditionExpression": "attribute_not_exists(operation_id) AND attribute_not_exists(record_key)"}},
        {"Put": {"TableName": table_name, "Item": head,
                 "ConditionExpression": "attribute_not_exists(operation_id) AND attribute_not_exists(record_key)"}},
        {"Put": {"TableName": table_name, "Item": _event_item(event, event_hash),
                 "ConditionExpression": "attribute_not_exists(operation_id) AND attribute_not_exists(record_key)"}},
        *linked_operation_records,
    ])
    return {"need_id": need_id, "criticality": criticality, "need_status": "OPEN",
            "created_at": instant.isoformat(), "search_started_at": instant.isoformat(),
            "search_deadline_at": (instant + timedelta(minutes=10)).isoformat() if criticality == "RED" else None,
            "search_status": "IN_PROGRESS", "event_hash": event_hash,
            "coordination_lane": "URGENT_10_MIN" if criticality == "RED" else "EXPEDITED" if criticality == "ORANGE" else "SCHEDULED",
            "operation_id": linked_operation_id,
            "operation_link_status": "CREATED_ATOMICALLY" if linked_operation_id else "NOT_LINKED"}


def record_search_result(
    *,
    client: Any,
    table_name: str,
    actor: Actor,
    need_id: str,
    result: str,
    evidence_reference: str,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Record a human-attested search outcome and calculate the RED ten-minute SLA."""
    if not (actor.has_role("buyer") or actor.has_role("merchant_owner")) or actor.identity_provider != "cognito":
        raise NeedError("An authenticated human participant is required.")
    result = _clean(result, "result", 20).upper()
    if result not in {"FOUND", "NOT_FOUND", "BLOCKED"}:
        raise NeedError("result must be FOUND, NOT_FOUND, or BLOCKED.")
    evidence_reference = _clean(evidence_reference, "evidence_reference", 500)
    partition = f"NEED#{_clean(need_id, 'need_id', 80)}"
    state = client.get_item(TableName=table_name, Key={
        "operation_id": {"S": partition}, "record_key": {"S": "NEED_STATE"}
    }, ConsistentRead=True).get("Item")
    head = client.get_item(TableName=table_name, Key={
        "operation_id": {"S": partition}, "record_key": {"S": "NEED_HEAD"}
    }, ConsistentRead=True).get("Item")
    if not state or not head:
        raise NeedError("Need does not exist or its evidence head is missing.")
    _assert_need_owner(state, actor)
    if state.get("need_status", {}).get("S") != "OPEN":
        raise NeedError("A completed need cannot receive a search result.")
    if state.get("search_status", {}).get("S") not in {"IN_PROGRESS", "EXPIRED"}:
        raise NeedError("Search is already closed or was not started.")
    started_raw = state.get("search_started_at", {}).get("S")
    if not started_raw:
        raise NeedError("Search start timestamp is missing.")
    try:
        started_at = datetime.fromisoformat(started_raw)
    except ValueError as exc:
        raise NeedError("Search start timestamp is invalid.") from exc
    instant = now or datetime.now(timezone.utc)
    if instant.tzinfo is None or instant.utcoffset() is None:
        raise NeedError("Timestamp must include a timezone.")
    instant = instant.astimezone(timezone.utc)
    elapsed = (instant - started_at).total_seconds()
    if elapsed < 0:
        raise NeedError("Search result timestamp cannot precede search start.")
    deadline_raw = state.get("search_deadline_at", {}).get("S", "")
    if deadline_raw:
        deadline = datetime.fromisoformat(deadline_raw)
        sla_status = "WITHIN_SLA" if instant <= deadline else "BREACHED"
    else:
        sla_status = "NOT_APPLICABLE"
    previous_hash = head.get("head_hash", {}).get("S")
    if not previous_hash:
        raise NeedError("Need evidence chain has no valid head.")
    event = OperationEvent(
        operation_id=partition,
        event_type="NEED_SEARCH_RESULT_RECORDED",
        epistemic_status=EpistemicStatus.DECLARED,
        actor_id=actor.actor_id,
        source_reference=evidence_reference,
        occurred_at=instant,
        payload={
            "result": result,
            "evidence_reference": evidence_reference,
            "search_started_at": started_at.isoformat(),
            "search_completed_at": instant.isoformat(),
            "elapsed_seconds": elapsed,
            "sla_status": sla_status,
        },
        previous_event_hash=previous_hash,
    )
    event_hash = calculate_event_hash(event, previous_hash)
    client.transact_write_items(TransactItems=[
        {"Update": {"TableName": table_name,
                    "Key": {"operation_id": {"S": partition}, "record_key": {"S": "NEED_STATE"}},
                    "UpdateExpression": "SET search_status = :closed, search_due_partition = :due_partition, search_result = :result, search_evidence_reference = :evidence, search_completed_at = :completed, search_elapsed_seconds = :elapsed, search_sla_status = :sla, updated_at = :updated",
                    "ConditionExpression": "created_by = :actor AND owner_role = :owner_role AND owner_organization_id = :owner_org AND need_status = :open AND (search_status = :in_progress OR search_status = :expired)",
                    "ExpressionAttributeValues": {
                        ":closed": {"S": "CLOSED"}, ":due_partition": {"S": "RED_CLOSED"},
                        ":expired": {"S": "EXPIRED"}, ":result": {"S": result},
                        ":evidence": {"S": evidence_reference}, ":completed": {"S": instant.isoformat()},
                        ":elapsed": {"N": str(elapsed)}, ":sla": {"S": sla_status},
                        ":updated": {"S": instant.isoformat()}, ":actor": {"S": actor.actor_id},
                        ":owner_role": {"S": state["owner_role"]["S"]},
                        ":owner_org": {"S": state.get("owner_organization_id", {}).get("S", "")},
                        ":open": {"S": "OPEN"}, ":in_progress": {"S": "IN_PROGRESS"},
                    }}},
        {"Update": {"TableName": table_name,
                    "Key": {"operation_id": {"S": partition}, "record_key": {"S": "NEED_HEAD"}},
                    "UpdateExpression": "SET head_hash = :new_hash, last_event_id = :event_id",
                    "ConditionExpression": "head_hash = :previous",
                    "ExpressionAttributeValues": {
                        ":new_hash": {"S": event_hash}, ":event_id": {"S": event.event_id},
                        ":previous": {"S": previous_hash},
                    }}},
        {"Put": {"TableName": table_name, "Item": _event_item(event, event_hash),
                 "ConditionExpression": "attribute_not_exists(operation_id) AND attribute_not_exists(record_key)"}},
    ])
    return {
        "need_id": need_id, "search_status": "CLOSED", "search_result": result,
        "search_started_at": started_at.isoformat(), "search_completed_at": instant.isoformat(),
        "search_elapsed_seconds": elapsed, "search_sla_status": sla_status,
        "evidence_reference": evidence_reference, "event_hash": event_hash,
    }


def change_criticality(
    *,
    client: Any,
    table_name: str,
    actor: Actor,
    need_id: str,
    criticality: str,
    now: datetime | None = None,
) -> dict[str, str]:
    """Only the human who owns the need may change RED/ORANGE/YELLOW priority."""
    if not (actor.has_role("buyer") or actor.has_role("merchant_owner")) or actor.identity_provider != "cognito":
        raise NeedError("An authenticated human participant is required.")
    if criticality not in CRITICALITIES:
        raise NeedError("Criticality must be RED, ORANGE, or YELLOW; GREEN is a completion state.")
    partition = f"NEED#{_clean(need_id, 'need_id', 80)}"
    state = client.get_item(TableName=table_name, Key={
        "operation_id": {"S": partition}, "record_key": {"S": "NEED_STATE"}
    }, ConsistentRead=True).get("Item")
    head = client.get_item(TableName=table_name, Key={
        "operation_id": {"S": partition}, "record_key": {"S": "NEED_HEAD"}
    }, ConsistentRead=True).get("Item")
    if not state or not head:
        raise NeedError("Need does not exist or its evidence head is missing.")
    owner_role, owner_organization_id = _assert_need_owner(state, actor)
    if state.get("need_status", {}).get("S") != "OPEN":
        raise NeedError("A completed need cannot be reprioritized.")
    previous_hash = head.get("head_hash", {}).get("S")
    if not previous_hash:
        raise NeedError("Need evidence chain has no valid head.")
    previous_priority = state.get("criticality", {}).get("S")
    instant = now or datetime.now(timezone.utc)
    if instant.tzinfo is None or instant.utcoffset() is None:
        raise NeedError("Timestamp must include a timezone.")
    instant = instant.astimezone(timezone.utc)
    event = OperationEvent(
        operation_id=partition,
        event_type="NEED_CRITICALITY_CHANGED",
        epistemic_status=EpistemicStatus.DECLARED,
        actor_id=actor.actor_id,
        source_reference="cognito:sub",
        occurred_at=instant,
        payload={"previous_criticality": previous_priority, "criticality": criticality,
                 "coordination_lane": "URGENT_10_MIN" if criticality == "RED" else "EXPEDITED" if criticality == "ORANGE" else "SCHEDULED"},
        previous_event_hash=previous_hash,
    )
    event_hash = calculate_event_hash(event, previous_hash)
    if criticality == "RED":
        priority_update = "SET criticality = :priority, coordination_lane = :lane, search_started_at = :search_started, search_deadline_at = :search_deadline, search_due_partition = :due_partition, search_status = :search_status, updated_at = :updated"
    else:
        priority_update = "SET criticality = :priority, coordination_lane = :lane, search_started_at = :search_started, search_due_partition = :due_partition, search_status = :search_status, updated_at = :updated REMOVE search_deadline_at"
    client.transact_write_items(TransactItems=[
        {"Update": {"TableName": table_name,
                    "Key": {"operation_id": {"S": partition}, "record_key": {"S": "NEED_STATE"}},
                    "UpdateExpression": priority_update,
                    "ConditionExpression": "created_by = :actor AND owner_role = :owner_role AND owner_organization_id = :owner_org AND need_status = :open AND criticality = :previous",
                    "ExpressionAttributeValues": {
                        ":priority": {"S": criticality}, ":lane": {"S": "URGENT_10_MIN" if criticality == "RED" else "EXPEDITED" if criticality == "ORANGE" else "SCHEDULED"}, ":updated": {"S": instant.isoformat()},
                        ":search_started": {"S": instant.isoformat()},
                        **({":search_deadline": {"S": (instant + timedelta(minutes=10)).isoformat()}} if criticality == "RED" else {}),
                        ":due_partition": {"S": "RED_ACTIVE" if criticality == "RED" else "NOT_RED"},
                        ":search_status": {"S": "IN_PROGRESS"},
                        ":actor": {"S": actor.actor_id}, ":open": {"S": "OPEN"},
                        ":owner_role": {"S": owner_role}, ":owner_org": {"S": owner_organization_id},
                        ":previous": {"S": previous_priority},
                    }}},
        {"Update": {"TableName": table_name,
                    "Key": {"operation_id": {"S": partition}, "record_key": {"S": "NEED_HEAD"}},
                    "UpdateExpression": "SET head_hash = :new_hash, last_event_id = :event_id",
                    "ConditionExpression": "head_hash = :previous",
                    "ExpressionAttributeValues": {
                        ":new_hash": {"S": event_hash}, ":event_id": {"S": event.event_id},
                        ":previous": {"S": previous_hash},
                    }}},
        {"Put": {"TableName": table_name, "Item": _event_item(event, event_hash),
                 "ConditionExpression": "attribute_not_exists(operation_id) AND attribute_not_exists(record_key)"}},
    ])
    return {"need_id": need_id, "criticality": criticality,
            "updated_at": instant.isoformat(), "event_hash": event_hash}


def complete_need(
    *,
    client: Any,
    table_name: str,
    actor: Actor,
    need_id: str,
    evidence_reference: str,
    now: datetime | None = None,
) -> dict[str, str]:
    """A human may close a need only with a durable evidence reference."""
    if not (actor.has_role("buyer") or actor.has_role("merchant_owner")) or actor.identity_provider != "cognito":
        raise NeedError("An authenticated human participant is required.")
    evidence_reference = _clean(evidence_reference, "evidence_reference", 500)
    partition = f"NEED#{_clean(need_id, 'need_id', 80)}"
    state = client.get_item(TableName=table_name, Key={
        "operation_id": {"S": partition}, "record_key": {"S": "NEED_STATE"}
    }, ConsistentRead=True).get("Item")
    head = client.get_item(TableName=table_name, Key={
        "operation_id": {"S": partition}, "record_key": {"S": "NEED_HEAD"}
    }, ConsistentRead=True).get("Item")
    if not state or not head:
        raise NeedError("Need not found or human ownership check failed.")
    owner_role, owner_organization_id = _assert_need_owner(state, actor)
    if state.get("need_status", {}).get("S") != "OPEN":
        raise NeedError("Need is already completed.")
    previous_hash = head.get("head_hash", {}).get("S")
    if not previous_hash:
        raise NeedError("Need evidence chain has no valid head.")
    instant = now or datetime.now(timezone.utc)
    if instant.tzinfo is None or instant.utcoffset() is None:
        raise NeedError("Timestamp must include a timezone.")
    instant = instant.astimezone(timezone.utc)
    event = OperationEvent(
        operation_id=partition,
        event_type="NEED_COMPLETED",
        epistemic_status=EpistemicStatus.DECLARED,
        actor_id=actor.actor_id,
        source_reference=evidence_reference,
        occurred_at=instant,
        payload={"status": "COMPLETED", "criticality_display": "GREEN",
                 "evidence_reference": evidence_reference},
        previous_event_hash=previous_hash,
    )
    event_hash = calculate_event_hash(event, previous_hash)
    client.transact_write_items(TransactItems=[
        {"Update": {"TableName": table_name,
                    "Key": {"operation_id": {"S": partition}, "record_key": {"S": "NEED_STATE"}},
                    "UpdateExpression": "SET need_status = :completed, completed_at = :completed_at, completion_evidence_reference = :evidence, updated_at = :updated",
                    "ConditionExpression": "created_by = :actor AND owner_role = :owner_role AND owner_organization_id = :owner_org AND need_status = :open",
                    "ExpressionAttributeValues": {
                        ":completed": {"S": TERMINAL_STATUS}, ":completed_at": {"S": instant.isoformat()},
                        ":evidence": {"S": evidence_reference}, ":updated": {"S": instant.isoformat()},
                        ":actor": {"S": actor.actor_id}, ":open": {"S": "OPEN"},
                        ":owner_role": {"S": owner_role}, ":owner_org": {"S": owner_organization_id},
                    }}},
        {"Update": {"TableName": table_name,
                    "Key": {"operation_id": {"S": partition}, "record_key": {"S": "NEED_HEAD"}},
                    "UpdateExpression": "SET head_hash = :new_hash, last_event_id = :event_id",
                    "ConditionExpression": "head_hash = :previous",
                    "ExpressionAttributeValues": {
                        ":new_hash": {"S": event_hash}, ":event_id": {"S": event.event_id},
                        ":previous": {"S": previous_hash},
                    }}},
        {"Put": {"TableName": table_name, "Item": _event_item(event, event_hash),
                 "ConditionExpression": "attribute_not_exists(operation_id) AND attribute_not_exists(record_key)"}},
    ])
    return {"need_id": need_id, "need_status": TERMINAL_STATUS, "criticality_display": "GREEN",
            "completed_at": instant.isoformat(), "evidence_reference": evidence_reference,
            "event_hash": event_hash}
