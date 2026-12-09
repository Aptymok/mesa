from datetime import datetime, timezone
import pytest
from mesa.contracts import Actor
from mesa.fulfillment import FulfillmentError, FulfillmentExecutor, FulfillmentObservation

class DB:
    def __init__(self):
        self.items = {
            ("op", "STATE"): {"buyer_id": {"S": "buyer"}, "operation_status": {"S": "PAID"},
                "payment_status": {"S": "PAID"}, "accepted_transaction_id": {"S": "tx"},
                "expected_qr_id": {"S": "qr-1"}, "expected_amount": {"S": "100"},
                "expected_currency": {"S": "MXN"}, "offer_id": {"S": "offer"},
                "fulfillment_status": {"S": "RELEASE_READY"}},
            ("op", "HEAD"): {"head_hash": {"S": "genesis-hash"}, "last_event_id": {"S": "initial"}},
            ("op", "PAYMENT#TX#tx"): {"classification": {"S": "ACCEPTED"},
                "epistemic_status": {"S": "OBSERVED"}, "qr_id": {"S": "qr-1"},
                "amount": {"S": "100"}, "currency": {"S": "MXN"}},
            ("op", "AUTH#auth"): {"buyer_id": {"S": "buyer"}, "merchant_id": {"S": "merchant"}, "offer_id": {"S": "offer"},
                "expires_at": {"S": "2027-01-01T00:00:00+00:00"}, "amount": {"S": "100"}, "currency": {"S": "MXN"}},
            ("op", "OFFER#offer"): {"merchant_id": {"S": "merchant"}, "offer_status": {"S": "CONFIRMED_BY_MERCHANT"},
                "quantity": {"N": "2"}, "amount": {"S": "100"}, "currency": {"S": "MXN"},
                "description": {"S": "2 shirts"}},
        }
    def get_item(self, **kwargs):
        key = (kwargs["Key"]["operation_id"]["S"], kwargs["Key"]["record_key"]["S"])
        return {"Item": self.items.get(key)}
    def put_item(self, **kwargs):
        item = kwargs["Item"]
        key = (item["operation_id"]["S"], item["record_key"]["S"])
        if key in self.items: raise RuntimeError("conditional conflict")
        self.items[key] = item
    def update_item(self, **kwargs):
        key = (kwargs["Key"]["operation_id"]["S"], kwargs["Key"]["record_key"]["S"])
        item = self.items[key]
        vals = kwargs["ExpressionAttributeValues"]
        if ":provider_status" in vals:
            item["provider_status"] = vals[":provider_status"]
            item["source_reference"] = vals[":source"]
            item["observed_at"] = vals[":at"]
            item["details_json"] = vals[":details"]
        if "external_reference" in vals:
            item["external_reference"] = vals[":external"]
            item["fulfillment_id"] = vals[":id"]
        if ":verified" in vals:
            item["verification_status"] = vals[":verified"]
            item["buyer_confirmation_reference"] = vals[":ref"]
        if ":unknown" in vals: item["status"] = vals[":unknown"]
        if ":status" in vals:
            item["status"] = vals[":status"]
            if ":id" in vals: item["fulfillment_id"] = vals[":id"]
    def transact_write_items(self, **kwargs):
        self.transaction = kwargs["TransactItems"]
        for action in self.transaction:
            if "Update" in action:
                update = action["Update"]
                key = (update["Key"]["operation_id"]["S"], update["Key"]["record_key"]["S"])
                item = self.items[key]
                values = update["ExpressionAttributeValues"]
                if ":target" in values: item["operation_status"] = values[":target"]
                if ":new_hash" in values:
                    item["head_hash"] = values[":new_hash"]
                    item["last_event_id"] = values[":event_id"]
            elif "Put" in action:
                item = action["Put"]["Item"]
                key = (item["operation_id"]["S"], item["record_key"]["S"])
                self.items[key] = item

class Adapter:
    def __init__(self, status="SUBMITTED"): self.status = status
    def create_fulfillment(self, command):
        return FulfillmentObservation("provider-order-1", self.status, "provider:orders",
            datetime(2026, 12, 9, tzinfo=timezone.utc), {"order": "observed"})
    def reconcile_fulfillment(self, *, idempotency_key, external_reference):
        return FulfillmentObservation(external_reference or "provider-order-1", self.status,
            "provider:lookup", datetime(2026, 12, 9, tzinfo=timezone.utc), {"lookup": "observed"})

def actor(role, actor_id):
    return Actor(actor_id, role, datetime(2026, 12, 9, tzinfo=timezone.utc), "test", roles=frozenset({role}))

def test_fulfillment_requires_executor_and_active_persisted_authorization():
    service = FulfillmentExecutor(dynamodb=DB(), table_name="mesa")
    with pytest.raises(FulfillmentError, match="executor"):
        service.execute(operation_id="op", authorization_id="auth", actor=actor("buyer", "buyer"),
                        adapter=Adapter())
    revoked_db = DB()
    revoked_db.items[("op", "AUTH_REVOCATION#auth")] = {"revoked_at": {"S": "2026-12-09T00:00:00+00:00"}}
    with pytest.raises(FulfillmentError, match="revoked"):
        FulfillmentExecutor(dynamodb=revoked_db, table_name="mesa").execute(
            operation_id="op", authorization_id="auth", actor=actor("fulfillment_executor", "worker"),
            adapter=Adapter())

def test_fulfillment_intent_is_idempotent_and_provider_observation_is_recorded():
    db = DB()
    service = FulfillmentExecutor(dynamodb=db, table_name="mesa")
    result = service.execute(operation_id="op", authorization_id="auth",
        actor=actor("fulfillment_executor", "worker"), adapter=Adapter("SUBMITTED"))
    assert result["provider_status"] == "SUBMITTED"
    with pytest.raises(FulfillmentError, match="reconcile"):
        service.execute(operation_id="op", authorization_id="auth",
            actor=actor("fulfillment_executor", "worker"), adapter=Adapter(), human_authorized=True)

def test_unknown_provider_outcome_is_not_blindly_retried_and_can_be_reconciled():
    db = DB()
    class TimeoutAdapter(Adapter):
        def create_fulfillment(self, command): raise TimeoutError("unknown")
    service = FulfillmentExecutor(dynamodb=db, table_name="mesa")
    with pytest.raises(FulfillmentError, match="reconcile"):
        service.execute(operation_id="op", authorization_id="auth",
            actor=actor("fulfillment_executor", "worker"), adapter=TimeoutAdapter(),
            human_authorized=True)
    intent = next(v for (op, key), v in db.items.items() if key.startswith("FULFILLMENT#INTENT#"))
    assert intent["status"]["S"] == "OUTCOME_UNKNOWN"

def test_buyer_confirmation_is_independent_and_required_for_verified_completion():
    db = DB()
    service = FulfillmentExecutor(dynamodb=db, table_name="mesa")
    result = service.execute(operation_id="op", authorization_id="auth",
        actor=actor("fulfillment_executor", "worker"), adapter=Adapter("FULFILLED"), human_authorized=True)
    with pytest.raises(FulfillmentError, match="not found"):
        service.confirm_buyer_delivery(operation_id="op", fulfillment_id="missing",
            buyer=actor("buyer", "buyer"), evidence_reference="buyer-confirmation")
    db.items[("op", "EVIDENCE#buyer-confirmation")] = {"uploaded_by": {"S": "buyer"}}
    confirmed = service.confirm_buyer_delivery(operation_id="op", fulfillment_id=result["fulfillment_id"],
        buyer=actor("buyer", "buyer"), evidence_reference="buyer-confirmation")
    assert confirmed["verification_status"] == "VERIFIED"


def test_reconciliation_updates_existing_provider_record_without_duplicate():
    db = DB()
    service = FulfillmentExecutor(dynamodb=db, table_name="mesa")
    first = service.execute(operation_id="op", authorization_id="auth",
        actor=actor("fulfillment_executor", "worker"), adapter=Adapter("SUBMITTED"), human_authorized=True)
    intent = next(v for (op, key), v in db.items.items() if key.startswith("FULFILLMENT#INTENT#"))
    idempotency_key = intent["idempotency_key"]["S"]
    reconciled = service.reconcile(operation_id="op", idempotency_key=idempotency_key,
                                   adapter=Adapter("FULFILLED"))
    assert reconciled["fulfillment_id"] == first["fulfillment_id"]
    record = db.items[("op", f"FULFILLMENT#{first['fulfillment_id']}")]
    assert record["provider_status"]["S"] == "FULFILLED"

def test_completion_requires_buyer_confirmation_and_closes_operation_state():
    db = DB()
    service = FulfillmentExecutor(dynamodb=db, table_name="mesa")
    result = service.execute(operation_id="op", authorization_id="auth",
        actor=actor("fulfillment_executor", "worker"), adapter=Adapter("FULFILLED"), human_authorized=True)
    with pytest.raises(FulfillmentError, match="confirmation"):
        service.complete_operation(operation_id="op", fulfillment_id=result["fulfillment_id"],
                                   actor=actor("fulfillment_executor", "worker"))
    db.items[("op", "EVIDENCE#buyer-confirmation")] = {"uploaded_by": {"S": "buyer"}}
    service.confirm_buyer_delivery(operation_id="op", fulfillment_id=result["fulfillment_id"],
        buyer=actor("buyer", "buyer"), evidence_reference="buyer-confirmation")
    completed = service.complete_operation(operation_id="op", fulfillment_id=result["fulfillment_id"],
                                           actor=actor("fulfillment_executor", "worker"))
    assert completed["operation_status"] == "COMPLETED"
    assert db.transaction
