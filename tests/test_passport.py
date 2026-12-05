from datetime import datetime, timezone

from mesa.contracts import EpistemicStatus, OperationEvent
from mesa.event_log import calculate_event_hash
from mesa.passport import _reconstruct_chain


def event(event_id, previous_hash, event_type):
    item_event = OperationEvent(
        event_id=event_id,
        operation_id="op-passport-test",
        event_type=event_type,
        epistemic_status=EpistemicStatus.OBSERVED,
        actor_id="actor-test",
        source_reference="source-test",
        occurred_at=datetime(2026, 12, 5, tzinfo=timezone.utc),
        payload={"status": event_type},
    )
    event_hash = calculate_event_hash(item_event, previous_hash)
    return {
        "event_id": {"S": event_id},
        "operation_id": {"S": "op-passport-test"},
        "event_type": {"S": event_type},
        "epistemic_status": {"S": "OBSERVED"},
        "actor_id": {"S": "actor-test"},
        "source_reference": {"S": "source-test"},
        "occurred_at": {"S": "2026-12-05T00:00:00+00:00"},
        "payload_json": {"S": '{"status":"' + event_type + '"}'},
        "previous_event_hash": {"S": previous_hash or ""},
        "event_hash": {"S": event_hash},
    }, event_hash


def test_reconstructs_hash_linked_events_in_order():
    first, first_hash = event("event-1", None, "REQUEST_CREATED")
    second, second_hash = event("event-2", first_hash, "OFFER_RECEIVED")
    ordered, status = _reconstruct_chain(
        [second, first],
        {"head_hash": {"S": second_hash}, "last_event_id": {"S": "event-2"}},
    )
    assert status == "VALID"
    assert [item["event_id"] for item in ordered] == ["event-1", "event-2"]


def test_detects_modified_event_payload():
    first, first_hash = event("event-1", None, "REQUEST_CREATED")
    first["payload_json"] = {"S": '{"status":"ALTERED"}'}
    ordered, status = _reconstruct_chain(
        [first],
        {"head_hash": {"S": first_hash}, "last_event_id": {"S": "event-1"}},
    )
    assert ordered == []
    assert status == "CONTRADICTED"


def test_passport_exposes_declared_buyer_request_from_state():
    from mesa.passport import build_operation_passport

    class Dynamo:
        def query(self, **kwargs):
            return {
                "Items": [
                    {
                        "operation_id": {"S": "op-request"},
                        "record_key": {"S": "STATE"},
                        "buyer_id": {"S": "buyer-1"},
                        "request_item_query": {"S": "20 playeras"},
                        "request_quantity": {"N": "20"},
                        "request_currency": {"S": "MXN"},
                        "request_notes": {"S": "Entrega viernes"},
                        "operation_status": {"S": "REQUESTED"},
                        "epistemic_status": {"S": "DECLARED"},
                    }
                ]
            }

    passport = build_operation_passport(
        client=Dynamo(), table_name="mesa-operation-events", operation_id="op-request"
    )
    assert passport["state"]["buyer_id"] == "buyer-1"
    assert passport["state"]["request_item_query"] == "20 playeras"
    assert passport["state"]["request_quantity"] == "20"
    assert passport["state"]["request_currency"] == "MXN"
    assert passport["state"]["request_notes"] == "Entrega viernes"
    assert passport["state"]["operation_status"] == "REQUESTED"
    assert passport["state"]["epistemic_status"] == "DECLARED"
