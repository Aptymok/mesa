from datetime import datetime, timezone
import pytest
from mesa.contracts import Actor
from mesa.operation_state import STATE_LABELS_ES, TRANSITIONS, TransitionRejected, validate_transition

def actor(role, organization_id=None, actor_id="actor-1"):
    return Actor(actor_id=actor_id, role=role, verified_at=datetime(2026, 12, 9, tzinfo=timezone.utc),
                 contact_reference="test", organization_id=organization_id, roles=frozenset({role}))

def test_complete_linear_state_sequence_and_labels():
    assert list(TRANSITIONS.items()) == [
        ("REQUESTED", "IN_RESEARCH"), ("IN_RESEARCH", "OFFERED"), ("OFFERED", "AUTHORIZED"),
        ("AUTHORIZED", "IN_EXECUTION"), ("IN_EXECUTION", "PAID"), ("PAID", "IN_FULFILLMENT"),
        ("IN_FULFILLMENT", "COMPLETED")]
    assert STATE_LABELS_ES["COMPLETED"] == "COMPLETADA"

@pytest.mark.parametrize("current,target", [
    ("REQUESTED", "OFFERED"), ("OFFERED", "PAID"), ("COMPLETED", "IN_RESEARCH"), ("PAID", "COMPLETED")])
def test_skipped_or_reversed_transitions_rejected(current, target):
    with pytest.raises(TransitionRejected):
        validate_transition(current_state=current, target_state=target, actor=actor("coordinator"),
                            persisted_state={}, evidence={})

def test_research_requires_buyer_or_coordinator():
    with pytest.raises(TransitionRejected):
        validate_transition(current_state="REQUESTED", target_state="IN_RESEARCH", actor=actor("merchant_owner"),
                            persisted_state={}, evidence={})

def test_offer_requires_merchant_authority_and_reference():
    with pytest.raises(TransitionRejected):
        validate_transition(current_state="IN_RESEARCH", target_state="OFFERED", actor=actor("buyer"),
                            persisted_state={}, evidence={"offer_id": "offer-1"})
    with pytest.raises(TransitionRejected):
        validate_transition(current_state="IN_RESEARCH", target_state="OFFERED", actor=actor("merchant_owner"),
                            persisted_state={}, evidence={})

def test_authorization_requires_buyer_and_reference():
    with pytest.raises(TransitionRejected):
        validate_transition(current_state="OFFERED", target_state="AUTHORIZED", actor=actor("coordinator"),
                            persisted_state={}, evidence={"authorization_id": "auth-1"})

def test_execution_requires_current_authorization():
    with pytest.raises(TransitionRejected):
        validate_transition(current_state="AUTHORIZED", target_state="IN_EXECUTION", actor=actor("coordinator"),
                            persisted_state={}, evidence={})
    with pytest.raises(TransitionRejected):
        validate_transition(current_state="AUTHORIZED", target_state="IN_EXECUTION", actor=actor("coordinator"),
                            persisted_state={"authorization_id": {"S": "a1"}, "authorization_revoked_at": {"S": "now"}},
                            evidence={})

def test_paid_requires_provider_authority_and_reference():
    with pytest.raises(TransitionRejected):
        validate_transition(current_state="IN_EXECUTION", target_state="PAID", actor=actor("buyer"),
                            persisted_state={}, evidence={"transaction_id": "tx-1"})
    with pytest.raises(TransitionRejected):
        validate_transition(current_state="IN_EXECUTION", target_state="PAID", actor=actor("payment_provider"),
                            persisted_state={}, evidence={})

def test_fulfillment_requires_accepted_payment():
    with pytest.raises(TransitionRejected):
        validate_transition(current_state="PAID", target_state="IN_FULFILLMENT", actor=actor("coordinator"),
                            persisted_state={}, evidence={})

def test_completion_requires_verified_receipt_and_authority():
    evidence = {"fulfillment_receipt_id": "r1", "fulfillment_verified": True}
    with pytest.raises(TransitionRejected):
        validate_transition(current_state="IN_FULFILLMENT", target_state="COMPLETED", actor=actor("buyer"),
                            persisted_state={}, evidence=evidence)
    with pytest.raises(TransitionRejected):
        validate_transition(current_state="IN_FULFILLMENT", target_state="COMPLETED", actor=actor("merchant_owner"),
                            persisted_state={}, evidence={"fulfillment_receipt_id": "r1", "fulfillment_verified": False})


class DynamoState:
    def __init__(self, items):
        self.items = dict(items)
        self.transactions = []
    def get_item(self, **kwargs):
        key = (kwargs["Key"]["operation_id"]["S"], kwargs["Key"]["record_key"]["S"])
        return {"Item": self.items.get(key)}
    def transact_write_items(self, **kwargs):
        actions = kwargs["TransactItems"]
        self.transactions.append(actions)
        for action in actions:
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

def test_persisted_transition_commits_state_event_and_head_atomically():
    from mesa.operation_state import transition_operation_state
    db = DynamoState({
        ("op", "STATE"): {"buyer_id": {"S": "buyer-1"}, "operation_status": {"S": "REQUESTED"}},
        ("op", "HEAD"): {"head_hash": {"S": "genesis"}},
    })
    result = transition_operation_state(
        client=db, table_name="mesa", operation_id="op", actor=actor("buyer", actor_id="buyer-1"),
        target_state="IN_RESEARCH", now=datetime(2026, 12, 9, tzinfo=timezone.utc),
    )
    assert result["current_state"] == "IN_RESEARCH"
    assert db.items[("op", "STATE")]["operation_status"]["S"] == "IN_RESEARCH"
    assert db.items[("op", "HEAD")]["head_hash"]["S"] == result["event_hash"]
    event = db.items[("op", f"EVENT#{result['event_id']}")]
    assert event["event_type"]["S"] == "OPERATION_STATE_CHANGED"
    assert len(db.transactions[0]) == 3

def test_paid_transition_requires_exact_observed_payment_record():
    from mesa.operation_state import transition_operation_state
    db = DynamoState({
        ("op", "STATE"): {"buyer_id": {"S": "buyer-1"}, "operation_status": {"S": "IN_EXECUTION"},
            "expected_qr_id": {"S": "qr-1"}, "expected_amount": {"S": "100"},
            "expected_currency": {"S": "MXN"}},
        ("op", "HEAD"): {"head_hash": {"S": "genesis"}},
        ("op", "PAYMENT#TX#tx-1"): {"classification": {"S": "ACCEPTED"},
            "epistemic_status": {"S": "OBSERVED"}, "qr_id": {"S": "qr-1"},
            "amount": {"S": "100"}, "currency": {"S": "MXN"}},
    })
    result = transition_operation_state(
        client=db, table_name="mesa", operation_id="op", actor=actor("payment_provider"),
        target_state="PAID", evidence={"transaction_id": "tx-1"},
    )
    assert result["current_state"] == "PAID"

def test_fulfillment_and_completion_require_provider_and_buyer_evidence():
    from mesa.operation_state import transition_operation_state
    db = DynamoState({
        ("op", "STATE"): {"buyer_id": {"S": "buyer-1"}, "operation_status": {"S": "PAID"},
            "accepted_transaction_id": {"S": "tx-1"}},
        ("op", "HEAD"): {"head_hash": {"S": "genesis"}},
        ("op", "PAYMENT#TX#tx-1"): {"classification": {"S": "ACCEPTED"},
            "epistemic_status": {"S": "OBSERVED"}},
    })
    started = transition_operation_state(
        client=db, table_name="mesa", operation_id="op", actor=actor("fulfillment_executor"),
        target_state="IN_FULFILLMENT",
    )
    assert started["current_state"] == "IN_FULFILLMENT"
    db.items[("op", "FULFILLMENT#receipt-1")] = {
        "verification_status": {"S": "VERIFIED"}, "merchant_id": {"S": "merchant-1"}}
    completed = transition_operation_state(
        client=db, table_name="mesa", operation_id="op", actor=actor("fulfillment_executor"),
        target_state="COMPLETED",
        evidence={"fulfillment_receipt_id": "receipt-1", "fulfillment_verified": True},
    )
    assert completed["current_state"] == "COMPLETED"
