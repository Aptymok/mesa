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


def test_passport_event_writer_appends_subsystem_trace_to_existing_hash_chain():
    from mesa.passport_events import append_operation_event
    class DB:
        def __init__(self):
            self.items = {("op-1", "HEAD"): {"head_hash": {"S": "genesis-hash"}}}
        def get_item(self, **kwargs):
            key = (kwargs["Key"]["operation_id"]["S"], kwargs["Key"]["record_key"]["S"])
            return {"Item": self.items.get(key)}
        def transact_write_items(self, **kwargs):
            for action in kwargs["TransactItems"]:
                if "Update" in action:
                    update = action["Update"]
                    key = (update["Key"]["operation_id"]["S"], update["Key"]["record_key"]["S"])
                    values = update["ExpressionAttributeValues"]
                    self.items[key]["head_hash"] = values[":new_hash"]
                    self.items[key]["last_event_id"] = values[":event_id"]
                if "Put" in action:
                    item = action["Put"]["Item"]
                    key = (item["operation_id"]["S"], item["record_key"]["S"])
                    self.items[key] = item
    db = DB()
    result = append_operation_event(
        dynamodb=db, table_name="mesa", operation_id="op-1",
        event_type="IOT_TELEMETRY_RETURNED", actor_id="device:relay-1",
        payload={"sensor_state": "CONFIRMED", "signature_verified": True},
    )
    assert result["event_hash"] == db.items[("op-1", "HEAD")]["head_hash"]["S"]
    stored = next(value for (op, key), value in db.items.items() if key.startswith("EVENT#"))
    assert stored["event_type"]["S"] == "IOT_TELEMETRY_RETURNED"
    assert stored["previous_event_hash"]["S"] == "genesis-hash"
