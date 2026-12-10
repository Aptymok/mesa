"""Human-authorized fulfillment execution with idempotent intent and reconciliation."""
from __future__ import annotations
import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Protocol
from uuid import uuid4
from mesa.contracts import Actor
from mesa.operation_state import transition_operation_state


class FulfillmentError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class FulfillmentCommand:
    operation_id: str
    merchant_id: str
    offer_id: str
    buyer_id: str
    quantity: int
    amount: str
    currency: str
    item_description: str
    idempotency_key: str


@dataclass(frozen=True, slots=True)
class FulfillmentObservation:
    external_reference: str
    provider_status: str
    source_reference: str
    observed_at: datetime
    details: dict[str, Any]


class FulfillmentAdapter(Protocol):
    def create_fulfillment(self, command: FulfillmentCommand) -> FulfillmentObservation: ...
    def reconcile_fulfillment(self, *, idempotency_key: str,
                              external_reference: str | None) -> FulfillmentObservation: ...


class FulfillmentExecutor:
    def __init__(self, *, dynamodb: Any, table_name: str):
        self.dynamodb = dynamodb
        self.table_name = table_name

    def execute_commerce(self, *, operation_id: str, authorization_id: str,
                         actor: Actor, commerce_executor: Any,
                         provider_adapter: Any, source_reference: str) -> dict[str, str]:
        """Run the existing commerce bridge through the normal paid/authorized fulfillment gate."""
        from mesa.commerce_writes import GuardedCommerceFulfillmentAdapter
        adapter = GuardedCommerceFulfillmentAdapter(
            executor=commerce_executor, provider_adapter=provider_adapter,
            operation_id=operation_id, authorization_id=authorization_id,
            source_reference=source_reference,
        )
        return self.execute(operation_id=operation_id, authorization_id=authorization_id,
                            actor=actor, adapter=adapter)

    def execute(self, *, operation_id: str, authorization_id: str,
                actor: Actor, adapter: FulfillmentAdapter) -> dict[str, str]:
        if not actor.has_role("fulfillment_executor"):
            raise FulfillmentError("A trusted fulfillment executor identity is required.")
        idempotency_key = hashlib.sha256(
            f"mesa:fulfillment:{operation_id}:{authorization_id}".encode("utf-8")
        ).hexdigest()
        intent_key = f"FULFILLMENT#INTENT#{idempotency_key}"
        if self._get(operation_id, intent_key):
            raise FulfillmentError("A fulfillment intent already exists; reconcile it instead of retrying creation.")
        state = self._get(operation_id, "STATE")
        if not state or self._s(state, "operation_status") != "PAID":
            raise FulfillmentError("Operation must be durably paid before fulfillment begins.")
        accepted_transaction_id = self._s(state, "accepted_transaction_id")
        if self._s(state, "payment_status") != "PAID" or not accepted_transaction_id:
            raise FulfillmentError("A durably accepted payment is required.")
        payment = self._get(operation_id, f"PAYMENT#TX#{accepted_transaction_id}")
        if (
            not payment
            or self._s(payment, "classification") != "ACCEPTED"
            or self._s(payment, "epistemic_status") != "OBSERVED"
            or self._s(payment, "qr_id") != self._s(state, "expected_qr_id")
            or self._s(payment, "amount") != self._s(state, "expected_amount")
            or self._s(payment, "currency").upper() != self._s(state, "expected_currency").upper()
        ):
            raise FulfillmentError("Accepted payment does not match the persisted operation QR and amount.")
        auth = self._get(operation_id, f"AUTH#{authorization_id}")
        if not auth or self._s(auth, "buyer_id") != self._s(state, "buyer_id"):
            raise FulfillmentError("A persisted buyer authorization is required.")
        if self._get(operation_id, f"AUTH_REVOCATION#{authorization_id}"):
            raise FulfillmentError("Buyer authorization has been revoked.")
        expires_at = datetime.fromisoformat(self._s(auth, "expires_at"))
        if expires_at.tzinfo is None or datetime.now(timezone.utc) >= expires_at.astimezone(timezone.utc):
            raise FulfillmentError("Buyer authorization has expired.")
        offer_id = self._s(auth, "offer_id")
        offer = self._get(operation_id, f"OFFER#{offer_id}")
        if not offer or self._s(offer, "offer_status") != "CONFIRMED_BY_MERCHANT":
            raise FulfillmentError("A merchant-confirmed offer is required.")
        merchant_id = self._s(offer, "merchant_id")
        if (
            merchant_id != self._s(auth, "merchant_id")
            or self._s(offer, "amount") != self._s(auth, "amount")
            or self._s(offer, "currency").upper() != self._s(auth, "currency").upper()
            or self._s(state, "offer_id") != offer_id
            or self._s(state, "expected_amount") != self._s(auth, "amount")
            or self._s(state, "expected_currency").upper() != self._s(auth, "currency").upper()
        ):
            raise FulfillmentError("Offer and buyer authorization details do not match.")
        command = FulfillmentCommand(
            operation_id=operation_id, merchant_id=merchant_id,
            offer_id=offer_id, buyer_id=self._s(state, "buyer_id"),
            quantity=int(self._s(offer, "quantity")),
            amount=self._s(offer, "amount"), currency=self._s(offer, "currency"),
            item_description=self._s(offer, "description"), idempotency_key=idempotency_key,
        )
        created_at = datetime.now(timezone.utc).isoformat()
        self.dynamodb.put_item(TableName=self.table_name, Item={
            "operation_id": {"S": operation_id}, "record_key": {"S": intent_key},
            "idempotency_key": {"S": idempotency_key}, "authorization_id": {"S": authorization_id},
            "merchant_id": {"S": merchant_id}, "status": {"S": "CREATING"},
            "created_at": {"S": created_at}, "epistemic_status": {"S": "DECLARED"},
        }, ConditionExpression="attribute_not_exists(operation_id) AND attribute_not_exists(record_key)")
        try:
            transition_operation_state(
                client=self.dynamodb, table_name=self.table_name, operation_id=operation_id,
                actor=actor, target_state="IN_FULFILLMENT",
                evidence={"transaction_id": self._s(state, "accepted_transaction_id")},
            )
        except Exception as exc:
            self.dynamodb.update_item(TableName=self.table_name, Key={
                "operation_id": {"S": operation_id}, "record_key": {"S": intent_key},
            }, UpdateExpression="SET #status = :blocked",
               ExpressionAttributeNames={"#status": "status"},
               ExpressionAttributeValues={":blocked": {"S": "BLOCKED_AUTHORITY"}})
            raise FulfillmentError("Fulfillment intent is recorded but execution is blocked by the lifecycle gate.") from exc
        try:
            observation = adapter.create_fulfillment(command)
            return self._persist_observation(
                operation_id=operation_id, intent_key=intent_key,
                idempotency_key=idempotency_key, observation=observation,
            )
        except Exception as exc:
            self.dynamodb.update_item(TableName=self.table_name, Key={
                "operation_id": {"S": operation_id}, "record_key": {"S": intent_key},
            }, UpdateExpression="SET #status = :unknown, failure_class = :failure",
               ExpressionAttributeNames={"#status": "status"},
               ExpressionAttributeValues={":unknown": {"S": "OUTCOME_UNKNOWN"},
                                          ":failure": {"S": type(exc).__name__}})
            raise FulfillmentError("Provider outcome is unknown; reconcile by idempotency key before any retry.") from exc

    def reconcile(self, *, operation_id: str, idempotency_key: str,
                  adapter: FulfillmentAdapter) -> dict[str, str]:
        intent_key = f"FULFILLMENT#INTENT#{idempotency_key}"
        intent = self._get(operation_id, intent_key)
        if not intent:
            raise FulfillmentError("Fulfillment intent was not found.")
        status = self._s(intent, "status")
        if status not in {"OUTCOME_UNKNOWN", "CREATING", "SUBMITTED", "FULFILLED"}:
            raise FulfillmentError("Fulfillment intent is not eligible for reconciliation.")
        external_reference = self._s(intent, "external_reference") or None
        observation = adapter.reconcile_fulfillment(
            idempotency_key=idempotency_key, external_reference=external_reference,
        )
        return self._persist_observation(
            operation_id=operation_id, intent_key=intent_key,
            idempotency_key=idempotency_key, observation=observation,
        )

    def confirm_buyer_delivery(self, *, operation_id: str, fulfillment_id: str,
                               buyer: Actor, evidence_reference: str) -> dict[str, str]:
        state = self._get(operation_id, "STATE")
        record = self._get(operation_id, f"FULFILLMENT#{fulfillment_id}")
        if not state or not record:
            raise FulfillmentError("Operation or fulfillment record was not found.")
        if not buyer.has_role("buyer") or buyer.actor_id != self._s(state, "buyer_id"):
            raise FulfillmentError("Only the buyer on this operation may confirm delivery.")
        if self._s(record, "provider_status") != "FULFILLED":
            raise FulfillmentError("Provider has not reported fulfillment.")
        if not evidence_reference.strip():
            raise FulfillmentError("Independent buyer delivery evidence is required.")
        evidence = self._get(operation_id, f"EVIDENCE#{evidence_reference}")
        if not evidence or self._s(evidence, "uploaded_by") != buyer.actor_id:
            raise FulfillmentError("Buyer confirmation must reference evidence uploaded by this buyer.")
        now = datetime.now(timezone.utc).isoformat()
        self.dynamodb.update_item(TableName=self.table_name, Key={
            "operation_id": {"S": operation_id}, "record_key": {"S": f"FULFILLMENT#{fulfillment_id}"},
        }, UpdateExpression="SET verification_status = :verified, buyer_confirmation_reference = :ref, buyer_confirmed_at = :at",
           ConditionExpression="provider_status = :fulfilled",
           ExpressionAttributeValues={":verified": {"S": "VERIFIED"},
                                      ":ref": {"S": evidence_reference},
                                      ":at": {"S": now},
                                      ":fulfilled": {"S": "FULFILLED"}})
        return {"fulfillment_id": fulfillment_id, "verification_status": "VERIFIED",
                "buyer_confirmed_at": now, "epistemic_status": "OBSERVED"}

    def _persist_observation(self, *, operation_id: str, intent_key: str,
                             idempotency_key: str,
                             observation: FulfillmentObservation) -> dict[str, str]:
        if observation.observed_at.tzinfo is None or not observation.source_reference.strip():
            raise FulfillmentError("Provider observation is missing timestamp or provenance.")
        if observation.provider_status not in {"SUBMITTED", "FULFILLED", "FAILED", "UNKNOWN"}:
            raise FulfillmentError("Provider returned an unsupported fulfillment status.")
        fulfillment_id = hashlib.sha256(
            f"{operation_id}:{idempotency_key}:{observation.external_reference}".encode("utf-8")
        ).hexdigest()[:32]
        at = observation.observed_at.astimezone(timezone.utc).isoformat()
        details = json.dumps(observation.details, sort_keys=True, ensure_ascii=False)
        record_key = f"FULFILLMENT#{fulfillment_id}"
        existing = self._get(operation_id, record_key)
        if existing:
            self.dynamodb.update_item(TableName=self.table_name, Key={
                "operation_id": {"S": operation_id}, "record_key": {"S": record_key},
            }, UpdateExpression="SET provider_status = :provider_status, source_reference = :source, observed_at = :at, details_json = :details",
               ExpressionAttributeValues={
                   ":provider_status": {"S": observation.provider_status},
                   ":source": {"S": observation.source_reference},
                   ":at": {"S": at},
                   ":details": {"S": details},
               })
        else:
            self.dynamodb.put_item(TableName=self.table_name, Item={
                "operation_id": {"S": operation_id}, "record_key": {"S": record_key},
                "fulfillment_id": {"S": fulfillment_id}, "idempotency_key": {"S": idempotency_key},
                "external_reference": {"S": observation.external_reference},
                "provider_status": {"S": observation.provider_status},
                "source_reference": {"S": observation.source_reference},
                "observed_at": {"S": at}, "details_json": {"S": details},
                "verification_status": {"S": "PENDING_BUYER_CONFIRMATION"},
                "epistemic_status": {"S": "OBSERVED"},
            }, ConditionExpression="attribute_not_exists(operation_id) AND attribute_not_exists(record_key)")
        self.dynamodb.update_item(TableName=self.table_name, Key={
            "operation_id": {"S": operation_id}, "record_key": {"S": intent_key},
        }, UpdateExpression="SET #status = :status, external_reference = :external, fulfillment_id = :id",
           ExpressionAttributeNames={"#status": "status"},
           ExpressionAttributeValues={":status": {"S": observation.provider_status},
                                      ":external": {"S": observation.external_reference},
                                      ":id": {"S": fulfillment_id}})
        self.dynamodb.update_item(TableName=self.table_name, Key={
            "operation_id": {"S": operation_id}, "record_key": {"S": "STATE"},
        }, UpdateExpression="SET fulfillment_status = :status, fulfillment_id = :id",
           ExpressionAttributeValues={":status": {"S": "IN_PROGRESS"},
                                      ":id": {"S": fulfillment_id}})
        return {"fulfillment_id": fulfillment_id, "provider_status": observation.provider_status,
                "verification_status": "PENDING_BUYER_CONFIRMATION", "observed_at": at,
                "epistemic_status": "OBSERVED"}

    def complete_operation(self, *, operation_id: str, fulfillment_id: str,
                            actor: Actor) -> dict[str, str]:
        if not actor.has_role("fulfillment_executor"):
            raise FulfillmentError("A trusted fulfillment executor identity is required.")
        receipt = self._get(operation_id, f"FULFILLMENT#{fulfillment_id}")
        if not receipt or self._s(receipt, "verification_status") != "VERIFIED":
            raise FulfillmentError("Independent buyer delivery confirmation is required.")
        result = transition_operation_state(
            client=self.dynamodb, table_name=self.table_name, operation_id=operation_id,
            actor=actor, target_state="COMPLETED",
            evidence={"fulfillment_receipt_id": fulfillment_id, "fulfillment_verified": True},
        )
        return {"operation_id": operation_id, "fulfillment_id": fulfillment_id,
                "operation_status": result["current_state"], "event_hash": result["event_hash"]}

    def _get(self, operation_id: str, record_key: str):
        return self.dynamodb.get_item(TableName=self.table_name, Key={
            "operation_id": {"S": operation_id}, "record_key": {"S": record_key},
        }, ConsistentRead=True).get("Item")

    @staticmethod
    def _s(item: Any, key: str) -> str:
        return (item.get(key, {}).get("S") or item.get(key, {}).get("N") or "") if isinstance(item, dict) else ""
