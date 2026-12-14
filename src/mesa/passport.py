"""Evidence-centered reconstruction of one MESA operation from DynamoDB records."""
from __future__ import annotations

import json
from datetime import datetime
from typing import Any, Mapping

from mesa.contracts import EpistemicStatus, OperationEvent
from mesa.event_log import calculate_event_hash
from mesa.reality_controls import completeness_diagnostics, sanitize_trace
from mesa.agent_proposals import build_agent_proposal


class OperationNotFound(LookupError):
    """No persisted records exist for the requested operation."""


def _string(item: Mapping[str, Any], key: str) -> str:
    attribute = item.get(key, {})
    value = attribute.get("S") if isinstance(attribute, Mapping) else None
    if value is None and isinstance(attribute, Mapping):
        value = attribute.get("N")
    return value if isinstance(value, str) else ""


def _decode_event(item: Mapping[str, Any]) -> tuple[OperationEvent, str | None]:
    try:
        payload = json.loads(_string(item, "payload_json"))
        occurred_at = datetime.fromisoformat(_string(item, "occurred_at"))
        previous = _string(item, "previous_event_hash") or None
        event = OperationEvent(
            event_id=_string(item, "event_id"),
            operation_id=_string(item, "operation_id"),
            event_type=_string(item, "event_type"),
            epistemic_status=EpistemicStatus(_string(item, "epistemic_status")),
            actor_id=_string(item, "actor_id") or None,
            source_reference=_string(item, "source_reference") or None,
            occurred_at=occurred_at,
            payload=payload,
            previous_event_hash=previous,
            event_hash=_string(item, "event_hash") or None,
        )
    except (ValueError, TypeError, json.JSONDecodeError) as exc:
        raise ValueError("Persisted event record is malformed.") from exc
    if not event.event_id or not event.operation_id or not event.event_type:
        raise ValueError("Persisted event record is missing its identity.")
    return event, previous


def _reconstruct_chain(
    records: list[Mapping[str, Any]],
    head: Mapping[str, Any] | None,
) -> tuple[list[dict[str, Any]], str]:
    if not records:
        return [], "NOT_OBSERVED"

    if head is None:
        return [], "INCOMPLETE"

    decoded: list[tuple[OperationEvent, str | None, bool]] = []
    try:
        for record in records:
            event, previous = _decode_event(record)
            calculated = calculate_event_hash(event, previous)
            stored = event.event_hash or ""
            decoded.append((event, previous, calculated == stored))
    except ValueError:
        return [], "CONTRADICTED"

    if not all(valid for _, _, valid in decoded):
        return [], "CONTRADICTED"

    by_previous: dict[str | None, list[OperationEvent]] = {}
    for event, previous, _ in decoded:
        by_previous.setdefault(previous, []).append(event)

    genesis = by_previous.get(None, [])
    if len(genesis) != 1:
        return [], "CONFLICTED"

    ordered: list[OperationEvent] = []
    current = genesis[0]
    seen: set[str] = set()
    while current.event_id not in seen:
        seen.add(current.event_id)
        ordered.append(current)
        successors = by_previous.get(current.event_hash, [])
        if not successors:
            break
        if len(successors) != 1:
            return [], "CONFLICTED"
        current = successors[0]

    if len(ordered) != len(decoded):
        return [], "INCOMPLETE"

    if head is not None:
        head_hash = _string(head, "head_hash")
        last_event_id = _string(head, "last_event_id")
        if (
            not ordered
            or head_hash != ordered[-1].event_hash
            or last_event_id != ordered[-1].event_id
        ):
            return [], "CONTRADICTED"

    return [
        {
            "event_id": event.event_id,
            "event_type": event.event_type,
            "epistemic_status": event.epistemic_status.value,
            "actor_id": event.actor_id,
            "source_reference": event.source_reference,
            "occurred_at": event.occurred_at.isoformat(),
            "payload": event.payload,
            "previous_event_hash": event.previous_event_hash,
            "event_hash": event.event_hash,
        }
        for event in ordered
    ], "VALID"


def build_operation_passport(
    *,
    client: Any,
    table_name: str,
    operation_id: str,
) -> dict[str, Any]:
    """Read and reconstruct the durable operation record; never infer missing events."""
    if not operation_id.strip():
        raise ValueError("operation_id is required.")

    items: list[Mapping[str, Any]] = []
    cursor = None
    while True:
        args: dict[str, Any] = {
            "TableName": table_name,
            "KeyConditionExpression": "operation_id = :operation_id",
            "ExpressionAttributeValues": {":operation_id": {"S": operation_id}},
            "ConsistentRead": True,
        }
        if cursor:
            args["ExclusiveStartKey"] = cursor
        response = client.query(**args)
        items.extend(response.get("Items", []))
        cursor = response.get("LastEvaluatedKey")
        if not cursor:
            break

    if not items:
        raise OperationNotFound(operation_id)

    access_audit_records: list[dict[str, str]] = []
    audit_cursor = None
    while True:
        audit_args: dict[str, Any] = {
            "TableName": table_name,
            "KeyConditionExpression": "operation_id = :operation_id",
            "ExpressionAttributeValues": {":operation_id": {"S": f"ACCESS_AUDIT#{operation_id}"}},
            "ConsistentRead": True,
        }
        if audit_cursor:
            audit_args["ExclusiveStartKey"] = audit_cursor
        audit_response = client.query(**audit_args)
        for audit_item in audit_response.get("Items", []):
            access_audit_records.append({
                "audit_id": _string(audit_item, "audit_id"),
                "actor_id": _string(audit_item, "actor_id"),
                "roles_json": _string(audit_item, "roles_json"),
                "decision": _string(audit_item, "decision"),
                "occurred_at": _string(audit_item, "occurred_at"),
                "event_type": _string(audit_item, "event_type"),
                "epistemic_status": _string(audit_item, "epistemic_status"),
            })
        audit_cursor = audit_response.get("LastEvaluatedKey")
        if not audit_cursor:
            break

    state = next((item for item in items if _string(item, "record_key") == "STATE"), None)
    head = next((item for item in items if _string(item, "record_key") == "HEAD"), None)
    event_records = [
        item for item in items if _string(item, "record_key").startswith("EVENT#")
    ]
    event_chain, chain_status = _reconstruct_chain(event_records, head)

    payment_intent = next(
        (item for item in items if _string(item, "record_key") == "PAYMENT#INTENT"),
        None,
    )
    payments = []
    for item in items:
        if not _string(item, "record_key").startswith("PAYMENT#TX#"):
            continue
        payments.append({
            "transaction_id": _string(item, "transaction_id"),
            "classification": _string(item, "classification"),
            "status": _string(item, "status"),
            "payment_method": _string(item, "payment_method"),
            "amount": _string(item, "amount"),
            "currency": _string(item, "currency"),
            "observed_at": _string(item, "observed_at"),
            "epistemic_status": _string(item, "epistemic_status"),
        })

    financial_evidence = []
    for item in items:
        if not _string(item, "record_key").startswith("FINANCIAL_EVIDENCE#"):
            continue
        try:
            evidence = json.loads(_string(item, "evidence_json") or "{}")
        except json.JSONDecodeError:
            evidence = {"evidence_status": "CONTRADICTED"}
        financial_evidence.append({"evidence_id": _string(item, "evidence_id"),
            "evidence_level": _string(item, "evidence_level"),
            "evidence_type": _string(item, "evidence_type"),
            "evidence_status": _string(item, "evidence_status"),
            "recorded_at": _string(item, "recorded_at"), "evidence": evidence})

    buyer_authorizations = []
    for item in items:
        key = _string(item, "record_key")
        if not key.startswith("AUTH#"):
            continue
        buyer_authorizations.append({
            "authorization_id": _string(item, "authorization_id"),
            "buyer_id": _string(item, "buyer_id"),
            "offer_id": _string(item, "offer_id"),
            "merchant_id": _string(item, "merchant_id"),
            "amount": _string(item, "amount"),
            "currency": _string(item, "currency"),
            "purpose": _string(item, "purpose"),
            "authorized_at": _string(item, "authorized_at"),
            "expires_at": _string(item, "expires_at"),
            "source_reference": _string(item, "source_reference"),
            "epistemic_status": _string(item, "epistemic_status"),
        })

    buyer_authorization_revocations = []
    for item in items:
        if not _string(item, "record_key").startswith("AUTH_REVOCATION#"):
            continue
        buyer_authorization_revocations.append({
            "authorization_id": _string(item, "authorization_id"),
            "buyer_id": _string(item, "buyer_id"),
            "revocation_id": _string(item, "revocation_id"),
            "revoked_at": _string(item, "revoked_at"),
            "source_reference": _string(item, "source_reference"),
            "epistemic_status": _string(item, "epistemic_status"),
        })

    merchant_consent = None
    merchant_consent_revocation = None
    if state:
        merchant_id = _string(state, "merchant_id")
        consent_id = _string(state, "merchant_account_consent_id")
        if merchant_id and consent_id:
            merchant_partition = f"MERCHANT#{merchant_id}"
            consent_item = client.get_item(
                TableName=table_name,
                Key={
                    "operation_id": {"S": merchant_partition},
                    "record_key": {"S": f"ACCOUNT_AUTH#{consent_id}"},
                },
                ConsistentRead=True,
            ).get("Item")
            if consent_item:
                merchant_consent = {
                    "consent_id": _string(consent_item, "consent_id"),
                    "merchant_id": _string(consent_item, "merchant_id"),
                    "owner_actor_id": _string(consent_item, "owner_actor_id"),
                    "bank_account_id": _string(consent_item, "bank_account_id"),
                    "declared_legal_name": _string(consent_item, "declared_legal_name"),
                    "authorized_at": _string(consent_item, "authorized_at"),
                    "source_reference": _string(consent_item, "source_reference"),
                    "epistemic_status": _string(consent_item, "epistemic_status"),
                }
            revocation_item = client.get_item(
                TableName=table_name,
                Key={
                    "operation_id": {"S": merchant_partition},
                    "record_key": {"S": f"ACCOUNT_AUTH_REVOCATION#{consent_id}"},
                },
                ConsistentRead=True,
            ).get("Item")
            if revocation_item:
                merchant_consent_revocation = {
                    "consent_id": _string(revocation_item, "consent_id"),
                    "owner_actor_id": _string(revocation_item, "owner_actor_id"),
                    "revocation_id": _string(revocation_item, "revocation_id"),
                    "revoked_at": _string(revocation_item, "revoked_at"),
                    "source_reference": _string(revocation_item, "source_reference"),
                    "epistemic_status": _string(revocation_item, "epistemic_status"),
                }

    offers = []
    for item in items:
        if not _string(item, "record_key").startswith("OFFER#"):
            continue
        offers.append({
            "offer_id": _string(item, "offer_id"),
            "merchant_id": _string(item, "merchant_id"),
            "merchant_owner_actor_id": _string(item, "merchant_owner_actor_id"),
            "source_reference": _string(item, "source_reference"),
            "description": _string(item, "description"),
            "quantity": _string(item, "quantity"),
            "amount": _string(item, "amount"),
            "currency": _string(item, "currency"),
            "observed_catalog_price": _string(item, "observed_catalog_price"),
            "catalog_observed_at": _string(item, "catalog_observed_at"),
            "created_at": _string(item, "created_at"),
            "expires_at": _string(item, "expires_at"),
            "offer_status": _string(item, "offer_status"),
            "epistemic_status": _string(item, "epistemic_status"),
            "event_id": _string(item, "event_id"),
            "event_hash": _string(item, "event_hash"),
        })

    receipts = []
    for item in items:
        if not _string(item, "record_key").startswith("WEBHOOK#"):
            continue
        details_text = _string(item, "details_json") or "{}"
        try:
            details = json.loads(details_text)
        except json.JSONDecodeError:
            details = {"parse_status": "CONTRADICTED"}
        receipts.append({
            "webhook_id": _string(item, "webhook_id"),
            "event_type": _string(item, "event_type"),
            "classification": _string(item, "classification"),
            "body_sha256": _string(item, "body_sha256"),
            "received_at": _string(item, "received_at"),
            "epistemic_status": _string(item, "epistemic_status"),
            "details": details,
        })

    evidence_records = []
    agent_runs = []
    agent_executions = []
    agent_handoffs = []
    for item in items:
        key = _string(item, "record_key")
        if key.startswith("EVIDENCE#"):
            evidence_records.append({
                "evidence_id": _string(item, "evidence_id"),
                "sha256": _string(item, "sha256"),
                "byte_length": _string(item, "byte_length"),
                "media_type": _string(item, "media_type"),
                "file_name": _string(item, "file_name"),
                "source_reference": _string(item, "source_reference"),
                "uploaded_by": _string(item, "uploaded_by"),
                "retention_until": _string(item, "retention_until"),
                "retention_minimum_until": _string(item, "retention_minimum_until"),
                "retention_policy": _string(item, "retention_policy"),
                "created_at": _string(item, "created_at"),
                "epistemic_status": _string(item, "epistemic_status"),
                "integrity_status": _string(item, "integrity_status"),
                "object_version_id": _string(item, "object_version_id"),
            })
        elif key.startswith("AGENT_RUN#"):
            agent_runs.append({
                "run_id": _string(item, "run_id"),
                "initiated_by_id": _string(item, "initiated_by_id") or "NOT_REPORTED",
                "initiated_by_role": _string(item, "initiated_by_role") or "NOT_REPORTED",
                "status": _string(item, "status"),
                "recorded_at": _string(item, "recorded_at"),
                "event_hash": _string(item, "event_hash"),
            })
        elif key.startswith("AGENT_EXECUTION#"):
            agent_executions.append({
                "execution_id": _string(item, "execution_id"),
                "run_id": _string(item, "run_id"),
                "agent_id": _string(item, "agent_id"),
                "agent_version": _string(item, "agent_version") or "NOT_REPORTED",
                "agent_responsibility": _string(item, "agent_responsibility") or "NOT_REPORTED",
                "status": _string(item, "status"),
                "provider": _string(item, "provider"),
                "model": _string(item, "model"),
                "model_version": _string(item, "model_version"),
                "prompt_sha256": _string(item, "prompt_sha256"),
                "response_sha256": _string(item, "response_sha256"),
                "prompt_snapshot": _string(item, "prompt_snapshot"),
                "response_snapshot": _string(item, "response_snapshot"),
                "output_json": _string(item, "output_json"),
                "error_code": _string(item, "error_code"),
                "executed_at": _string(item, "executed_at"),
            })
        elif key.startswith("AGENT_HANDOFF#"):
            agent_handoffs.append({
                "handoff_id": _string(item, "handoff_id"),
                "run_id": _string(item, "run_id"),
                "from_agent": _string(item, "from_agent"),
                "to_agent": _string(item, "to_agent"),
                "reason": _string(item, "reason"),
                "created_at": _string(item, "created_at"),
            })

    fulfillment_intents = []
    fulfillment_receipts = []
    for item in items:
        key = _string(item, "record_key")
        if key.startswith("FULFILLMENT#INTENT#"):
            fulfillment_intents.append({
                "idempotency_key": _string(item, "idempotency_key"),
                "authorization_id": _string(item, "authorization_id"),
                "merchant_id": _string(item, "merchant_id"),
                "status": _string(item, "status"),
                "external_reference": _string(item, "external_reference"),
                "created_at": _string(item, "created_at"),
                "epistemic_status": _string(item, "epistemic_status"),
            })
        elif key.startswith("FULFILLMENT#"):
            fulfillment_receipts.append({
                "fulfillment_id": _string(item, "fulfillment_id"),
                "idempotency_key": _string(item, "idempotency_key"),
                "external_reference": _string(item, "external_reference"),
                "provider_status": _string(item, "provider_status"),
                "source_reference": _string(item, "source_reference"),
                "observed_at": _string(item, "observed_at"),
                "verification_status": _string(item, "verification_status"),
                "buyer_confirmation_reference": _string(item, "buyer_confirmation_reference"),
                "buyer_confirmed_at": _string(item, "buyer_confirmed_at"),
                "epistemic_status": _string(item, "epistemic_status"),
            })

    state_fields = {}
    if state:
        for field in (
            "merchant_id", "buyer_id", "request_item_query", "request_quantity",
            "request_currency", "request_notes", "operation_status", "epistemic_status",
            "merchant_owner_actor_id",
            "merchant_account_consent_id", "merchant_account_authorized_at", "merchant_account_authorization_source",
            "merchant_owner_verified_at", "buyer_verified_at", "buyer_authorization_source_reference", "authorization_id", "offer_id",
            "payment_status", "fulfillment_status", "expected_amount",
            "expected_currency", "expected_qr_id", "merchant_bank_account_id",
            "created_at", "qr_created_at",
        ):
            value = _string(state, field)
            if value:
                state_fields[field] = value

    intent_fields = {}
    if payment_intent:
        for field in (
            "intent_status", "merchant_account_consent_id", "offer_source_reference", "amount", "currency",
            "bank_account_id", "account_holder_name", "merchant_declared_legal_name",
            "merchant_owner_actor_id", "merchant_account_authorized_at",
            "merchant_account_authorization_source", "merchant_owner_verified_at",
            "buyer_verified_at", "buyer_authorization_source_reference", "authorization_authorized_at", "authorization_expires_at",
            "authorization_purpose", "offer_description", "offer_observed_at",
            "offer_expires_at", "num_ref", "concept", "created_at", "qr_id", "qr_string", "qr_image_base64", "expiration_seconds",
        ):
            value = _string(payment_intent, field)
            if value:
                intent_fields[field] = value

    store_observations = []
    for event in event_chain:
        store = event.get("payload", {}).get("store")
        if isinstance(store, Mapping):
            store_observations.append({
                **sanitize_trace(store),
                "observed_at": event.get("occurred_at"),
                "source_event_id": event.get("event_id"),
                "epistemic_status": event.get("epistemic_status", "NOT_REPORTED"),
            })

    diagnostics = completeness_diagnostics(
        event_chain,
        operation_status=state_fields.get("operation_status"),
        chain_status=chain_status,
    )

    agent_proposal = build_agent_proposal(
        operation_id=operation_id, state=state_fields, events=event_chain,
        buyer_authorizations=buyer_authorizations,
        buyer_authorization_revocations=buyer_authorization_revocations,
        merchant_consent=merchant_consent,
        merchant_consent_revocation=merchant_consent_revocation,
    )

    return {
        "operation_id": operation_id,
        "reconstruction_status": "OBSERVED",
        "event_chain_status": chain_status,
        "completeness_diagnostics": diagnostics,
        "access_audit": sorted(access_audit_records, key=lambda value: value["occurred_at"]),
        "store_observations": store_observations,
        "agent_proposal": agent_proposal,
        "state": state_fields if state else {"epistemic_status": "NOT_OBSERVED"},
        "payment_intent": intent_fields if payment_intent else {"epistemic_status": "NOT_OBSERVED"},
        "buyer_authorizations": buyer_authorizations,
        "buyer_authorization_revocations": buyer_authorization_revocations,
        "offers": sorted(offers, key=lambda value: value["created_at"]),
        "merchant_account_consent": merchant_consent or {"epistemic_status": "NOT_OBSERVED"},
        "merchant_account_consent_revocation": merchant_consent_revocation or {"epistemic_status": "NOT_OBSERVED"},
        "events": sanitize_trace(event_chain),
        "payments": sorted(payments, key=lambda value: value["observed_at"]),
        "financial_evidence": sorted(financial_evidence, key=lambda value: value["recorded_at"]),
        "webhook_receipts": sorted(receipts, key=lambda value: value["received_at"]),
        "evidence_records": sorted(evidence_records, key=lambda value: value["created_at"]),
        "agent_runs": sorted(agent_runs, key=lambda value: value["recorded_at"]),
        "agent_executions": sanitize_trace(sorted(agent_executions, key=lambda value: value["executed_at"])),
        "agent_handoffs": sorted(agent_handoffs, key=lambda value: value["created_at"]),
        "fulfillment_intents": sorted(fulfillment_intents, key=lambda value: value["created_at"]),
        "fulfillment_receipts": sorted(fulfillment_receipts, key=lambda value: value["observed_at"]),
        "limitations": [
            "This passport contains only records durably present in the MESA DynamoDB table.",
            "It does not infer missing buyer, merchant, offer, fulfillment, or payment events.",
            "A VALID event hash chain does not independently prove the truth of the event payloads.",
            "Fulfillment intent, provider observations, and buyer verification are reconstructed from separate persisted records.",
            "Evidence object digests establish byte integrity, not the truth or legal validity of the submitted content.",
            "Agent execution records are included only when the runtime durably persists them for this operation.",
        ],
    }
