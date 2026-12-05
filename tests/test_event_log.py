from datetime import datetime, timezone

from mesa.contracts import EpistemicStatus, OperationEvent
from mesa.event_log import calculate_event_hash, canonical_event_bytes


def test_event_hash_is_deterministic_and_bound_to_previous_hash():
    event = OperationEvent(
        event_id="evt-1",
        operation_id="op-1",
        event_type="REQUEST_CREATED",
        epistemic_status=EpistemicStatus.DECLARED,
        actor_id="buyer-1",
        occurred_at=datetime(2026, 12, 5, tzinfo=timezone.utc),
        payload={"quantity": 4, "item": "quesadillas"},
    )
    first = calculate_event_hash(event, None)
    assert first == calculate_event_hash(event, None)
    assert first != calculate_event_hash(event, "prior-hash")


def test_canonical_event_bytes_ignore_dictionary_insertion_order():
    base = dict(
        event_id="evt-2", operation_id="op-1", event_type="OFFER_RECEIVED",
        epistemic_status=EpistemicStatus.OBSERVED, actor_id="merchant-1",
        occurred_at=datetime(2026, 12, 5, tzinfo=timezone.utc),
    )
    left = OperationEvent(**base, payload={"amount": "125.00", "currency": "MXN"})
    right = OperationEvent(**base, payload={"currency": "MXN", "amount": "125.00"})
    assert canonical_event_bytes(left, None) == canonical_event_bytes(right, None)
