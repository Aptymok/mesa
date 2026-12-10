"""Deterministic, authority-gated MESA operation state transitions."""
from __future__ import annotations
import json
from datetime import datetime, timezone
from typing import Any, Mapping
from uuid import uuid4
from mesa.contracts import Actor, EpistemicStatus, OperationEvent
from mesa.event_log import calculate_event_hash

class TransitionRejected(ValueError):
    """The transition is illegal, unauthorized, or lacks durable evidence."""

TRANSITIONS = {
    "REQUESTED": "IN_RESEARCH",
    "IN_RESEARCH": "OFFERED",
    "OFFERED": "AUTHORIZED",
    "AUTHORIZED": "IN_EXECUTION",
    "IN_EXECUTION": "PAID",
    "PAID": "IN_FULFILLMENT",
    "IN_FULFILLMENT": "COMPLETED",
}
STATE_LABELS_ES = {
    "REQUESTED": "SOLICITADA", "IN_RESEARCH": "EN INVESTIGACIÓN",
    "OFFERED": "OFERTADA", "AUTHORIZED": "AUTORIZADA",
    "IN_EXECUTION": "EN EJECUCIÓN", "PAID": "PAGADA",
    "IN_FULFILLMENT": "EN CUMPLIMIENTO", "COMPLETED": "COMPLETADA",
}

def _s(item: Mapping[str, Any], field: str) -> str:
    value = item.get(field, {})
    if isinstance(value, Mapping):
        raw = value.get("S") or value.get("N")
        return raw if isinstance(raw, str) else ""
    return ""

def _require_role(actor: Actor, *roles: str) -> None:
    if not any(actor.has_role(role) for role in roles):
        raise TransitionRejected("The authenticated actor lacks authority for this transition.")

def validate_transition(*, current_state: str, target_state: str, actor: Actor,
                        persisted_state: Mapping[str, Any], evidence: Mapping[str, Any]) -> None:
    if TRANSITIONS.get(current_state) != target_state:
        raise TransitionRejected(f"Illegal transition from {current_state} to {target_state}.")
    if target_state == "IN_RESEARCH":
        _require_role(actor, "buyer", "coordinator")
    elif target_state == "OFFERED":
        _require_role(actor, "merchant_owner")
        if not evidence.get("offer_id"):
            raise TransitionRejected("A persisted merchant offer reference is required.")
    elif target_state == "AUTHORIZED":
        _require_role(actor, "buyer")
        if not evidence.get("authorization_id"):
            raise TransitionRejected("A persisted buyer authorization reference is required.")
    elif target_state == "IN_EXECUTION":
        _require_role(actor, "coordinator")
        if not _s(persisted_state, "authorization_id") or _s(persisted_state, "authorization_revoked_at"):
            raise TransitionRejected("A current, non-revoked persisted authorization is required.")
    elif target_state == "PAID":
        _require_role(actor, "payment_provider")
        if not evidence.get("transaction_id"):
            raise TransitionRejected("A provider transaction reference is required.")
    elif target_state == "IN_FULFILLMENT":
        _require_role(actor, "coordinator", "fulfillment_executor")
        if not _s(persisted_state, "accepted_transaction_id"):
            raise TransitionRejected("A durably accepted payment is required.")
    elif target_state == "COMPLETED":
        _require_role(actor, "merchant_owner", "fulfillment_executor")
        if not evidence.get("fulfillment_receipt_id") or evidence.get("fulfillment_verified") is not True:
            raise TransitionRejected("An independently verified fulfillment receipt is required.")

def transition_operation_state(*, client: Any, table_name: str, operation_id: str,
                               actor: Actor, target_state: str,
                               evidence: Mapping[str, Any] | None = None,
                               now: datetime | None = None) -> dict[str, str]:
    """Persist state, event, and event-chain head in one DynamoDB transaction."""
    if not operation_id.strip():
        raise TransitionRejected("operation_id is required.")
    evidence = dict(evidence or {})
    state_key = {"operation_id": {"S": operation_id}, "record_key": {"S": "STATE"}}
    head_key = {"operation_id": {"S": operation_id}, "record_key": {"S": "HEAD"}}
    state = client.get_item(TableName=table_name, Key=state_key, ConsistentRead=True).get("Item")
    head = client.get_item(TableName=table_name, Key=head_key, ConsistentRead=True).get("Item")
    if not state or not head:
        raise TransitionRejected("Operation state or event-chain head is not observed.")
    current_state = _s(state, "operation_status")
    previous_hash = _s(head, "head_hash")
    if not current_state or not previous_hash:
        raise TransitionRejected("Persisted operation state or event-chain head is incomplete.")
    if target_state == "IN_RESEARCH" and actor.has_role("buyer") and _s(state, "buyer_id") != actor.actor_id:
        raise TransitionRejected("Only the buyer who created this operation may start its research.")
    if target_state == "IN_EXECUTION":
        authorization_id = _s(state, "authorization_id")
        authorization = client.get_item(TableName=table_name, Key={
            "operation_id": {"S": operation_id}, "record_key": {"S": f"AUTH#{authorization_id}"},
        }, ConsistentRead=True).get("Item") if authorization_id else None
        revocation = client.get_item(TableName=table_name, Key={
            "operation_id": {"S": operation_id}, "record_key": {"S": f"AUTH_REVOCATION#{authorization_id}"},
        }, ConsistentRead=True).get("Item") if authorization_id else None
        if not authorization or revocation or _s(authorization, "buyer_id") != _s(state, "buyer_id"):
            raise TransitionRejected("A persisted, active buyer authorization is required.")
    validation_state = dict(state)
    if target_state == "IN_EXECUTION":
        authorization_id = str(evidence.get("authorization_id") or "")
        authorization = client.get_item(TableName=table_name, Key={
            "operation_id": {"S": operation_id}, "record_key": {"S": f"AUTH#{authorization_id}"},
        }, ConsistentRead=True).get("Item") if authorization_id else None
        revocation = client.get_item(TableName=table_name, Key={
            "operation_id": {"S": operation_id}, "record_key": {"S": f"AUTH_REVOCATION#{authorization_id}"},
        }, ConsistentRead=True).get("Item") if authorization_id else None
        if not authorization or revocation or _s(authorization, "buyer_id") != _s(state, "buyer_id"):
            raise TransitionRejected("A persisted, active buyer authorization is required.")
        validation_state["authorization_id"] = {"S": authorization_id}
    validate_transition(current_state=current_state, target_state=target_state,
                        actor=actor, persisted_state=validation_state, evidence=evidence)

    if target_state == "OFFERED":
        offer_id = str(evidence["offer_id"])
        offer = client.get_item(TableName=table_name, Key={
            "operation_id": {"S": operation_id}, "record_key": {"S": f"OFFER#{offer_id}"},
        }, ConsistentRead=True).get("Item")
        if (
            not offer
            or _s(offer, "offer_status") != "CONFIRMED_BY_MERCHANT"
            or _s(offer, "merchant_id") != (actor.organization_id or "")
            or _s(offer, "merchant_owner_actor_id") != actor.actor_id
        ):
            raise TransitionRejected("The confirmed offer must belong to the authenticated merchant owner.")
    elif target_state == "AUTHORIZED":
        auth_id = str(evidence["authorization_id"])
        auth = client.get_item(TableName=table_name, Key={
            "operation_id": {"S": operation_id}, "record_key": {"S": f"AUTH#{auth_id}"},
        }, ConsistentRead=True).get("Item")
        revoked = client.get_item(TableName=table_name, Key={
            "operation_id": {"S": operation_id}, "record_key": {"S": f"AUTH_REVOCATION#{auth_id}"},
        }, ConsistentRead=True).get("Item")
        if not auth or _s(auth, "buyer_id") != actor.actor_id or revoked:
            raise TransitionRejected("The buyer authorization must be persisted, owned by this buyer, and active.")
    elif target_state == "PAID":
        tx_id = str(evidence["transaction_id"])
        payment = client.get_item(TableName=table_name, Key={
            "operation_id": {"S": operation_id}, "record_key": {"S": f"PAYMENT#TX#{tx_id}"},
        }, ConsistentRead=True).get("Item")
        if (
            not payment
            or _s(payment, "classification") != "ACCEPTED"
            or _s(payment, "epistemic_status") != EpistemicStatus.OBSERVED.value
            or _s(payment, "qr_id") != _s(state, "expected_qr_id")
            or _s(payment, "bank_account_id") != _s(state, "merchant_bank_account_id")
            or _s(payment, "amount") != _s(state, "expected_amount")
            or _s(payment, "currency").upper() != _s(state, "expected_currency").upper()
        ):
            raise TransitionRejected("The provider transaction does not match the expected observed payment.")
    elif target_state == "IN_FULFILLMENT":
        transaction_id = _s(state, "accepted_transaction_id")
        payment = client.get_item(TableName=table_name, Key={
            "operation_id": {"S": operation_id}, "record_key": {"S": f"PAYMENT#TX#{transaction_id}"},
        }, ConsistentRead=True).get("Item") if transaction_id else None
        if (
            not payment
            or _s(payment, "classification") != "ACCEPTED"
            or _s(payment, "epistemic_status") != EpistemicStatus.OBSERVED.value
        ):
            raise TransitionRejected("A durably accepted provider payment is required to begin fulfillment.")
    elif target_state == "COMPLETED":
        receipt_id = str(evidence["fulfillment_receipt_id"])
        receipt = client.get_item(TableName=table_name, Key={
            "operation_id": {"S": operation_id}, "record_key": {"S": f"FULFILLMENT#{receipt_id}"},
        }, ConsistentRead=True).get("Item")
        if not receipt or _s(receipt, "verification_status") != "VERIFIED":
            raise TransitionRejected("The fulfillment receipt is not independently verified.")
        if _s(receipt, "merchant_id") != (actor.organization_id or "") and not actor.has_role("fulfillment_executor"):
            raise TransitionRejected("The fulfillment receipt does not belong to this merchant.")

    instant = now or datetime.now(timezone.utc)
    if instant.tzinfo is None or instant.utcoffset() is None:
        raise TransitionRejected("Transition timestamp must include a timezone.")
    occurred_at = instant.astimezone(timezone.utc).isoformat()
    event = OperationEvent(
        event_id=str(uuid4()), operation_id=operation_id, event_type="OPERATION_STATE_CHANGED",
        epistemic_status=EpistemicStatus.OBSERVED if target_state == "PAID" else EpistemicStatus.DECLARED,
        actor_id=actor.actor_id, source_reference=actor.identity_provider or "authenticated_actor",
        occurred_at=instant.astimezone(timezone.utc),
        payload={"from": current_state, "to": target_state,
                 "from_label_es": STATE_LABELS_ES[current_state], "to_label_es": STATE_LABELS_ES[target_state],
                 "evidence": evidence},
        previous_event_hash=previous_hash,
    )
    event_hash = calculate_event_hash(event, previous_hash)
    event_item = {
        "operation_id": {"S": operation_id}, "record_key": {"S": f"EVENT#{event.event_id}"},
        "event_id": {"S": event.event_id}, "event_type": {"S": event.event_type},
        "epistemic_status": {"S": event.epistemic_status.value}, "actor_id": {"S": actor.actor_id},
        "source_reference": {"S": event.source_reference or ""}, "occurred_at": {"S": occurred_at},
        "payload_json": {"S": json.dumps(event.payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)},
        "previous_event_hash": {"S": previous_hash}, "event_hash": {"S": event_hash},
    }
    client.transact_write_items(TransactItems=[
        {"Update": {"TableName": table_name, "Key": state_key,
         "UpdateExpression": "SET operation_status = :target, updated_at = :occurred",
         "ConditionExpression": "operation_status = :current",
         "ExpressionAttributeValues": {":target": {"S": target_state}, ":occurred": {"S": occurred_at},
                                       ":current": {"S": current_state}}}},
        {"Update": {"TableName": table_name, "Key": head_key,
         "UpdateExpression": "SET head_hash = :new_hash, last_event_id = :event_id",
         "ConditionExpression": "head_hash = :previous",
         "ExpressionAttributeValues": {":new_hash": {"S": event_hash}, ":event_id": {"S": event.event_id},
                                       ":previous": {"S": previous_hash}}}},
        {"Put": {"TableName": table_name, "Item": event_item,
         "ConditionExpression": "attribute_not_exists(operation_id) AND attribute_not_exists(record_key)"}},
    ])
    return {"operation_id": operation_id, "previous_state": current_state, "current_state": target_state,
            "event_id": event.event_id, "event_hash": event_hash, "occurred_at": occurred_at}
