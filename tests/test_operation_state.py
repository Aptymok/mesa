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
