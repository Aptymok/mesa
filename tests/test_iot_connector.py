from datetime import datetime, timezone
import pytest

from mesa.contracts import Actor
from mesa.iot_connector import (
    DeterministicIoTSimulator, IoTActuator, IoTError, IoTCommand,
    WebhookIoTAdapter, sign_telemetry,
)


class DB:
    def __init__(self): self.items = {}
    def put_item(self, **kwargs):
        item = kwargs["Item"]
        key = (item["operation_id"]["S"], item["record_key"]["S"])
        if key in self.items: raise RuntimeError("conditional conflict")
        self.items[key] = item
    def update_item(self, **kwargs):
        key = (kwargs["Key"]["operation_id"]["S"], kwargs["Key"]["record_key"]["S"])
        item = self.items[key]
        vals = kwargs["ExpressionAttributeValues"]
        for name, value in vals.items():
            if name == ":unknown": item["status"] = value
            if name == ":invalid": item["status"] = value
            if name == ":returned": item["status"] = value
            if name == ":telemetry": item["telemetry_json"] = value
            if name == ":signature": item["telemetry_signature"] = value


def actor(role="fulfillment_executor"):
    return Actor("agent-1", role, datetime.now(timezone.utc), "test", roles=frozenset({role}))


def setup(authority=None):
    db, events = DB(), []
    service = IoTActuator(
        dynamodb=db, table_name="mesa",
        authority_loader=lambda op, auth: authority or {
            "operation_status": "PAID", "payment_status": "PAID",
            "authorization_active": True, "authorization_id": auth,
        },
        append_event=lambda **event: events.append(event),
    )
    return db, events, service


def test_iot_simulator_returns_signed_telemetry_and_appends_both_directions():
    db, events, service = setup()
    simulator = DeterministicIoTSimulator(device_secret="device-secret-at-least-16")
    result = service.dispatch(
        operation_id="op-1", authorization_id="auth-1", actor=actor(),
        device_id="relay-01", action="turn_on", payload={"duration_ms": 500, "api_key": "should-not-leak", "contact_email": "person@example.com"},
        adapter=simulator, device_secret="device-secret-at-least-16",
    )
    assert result["status"] == "RETURN_OBSERVED"
    assert result["signature_verified"] is True
    assert [e["event_type"] for e in events] == [
        "IOT_ACTUATION_DISPATCHED", "IOT_TELEMETRY_RETURNED"
    ]
    assert events[1]["payload"]["signature_verified"] is True
    assert events[0]["payload"]["payload"]["api_key"] == "[REDACTED]"
    assert events[0]["payload"]["payload"]["contact_email"] == "[REDACTED_EMAIL]"
    assert len(events[0]["payload"]["input_sha256"]) == 64
    assert len(events[1]["payload"]["return_sha256"]) == 64
    intent = next(item for (op, key), item in db.items.items() if key.startswith("IOT#COMMAND#"))
    assert intent["status"]["S"] == "RETURN_OBSERVED"


def test_iot_actuation_requires_paid_operation_and_active_authorization():
    db, events, service = setup(authority={
        "operation_status": "PAID", "payment_status": "PENDING",
        "authorization_active": False, "authorization_id": "auth-1",
    })
    with pytest.raises(IoTError, match="observed payment"):
        service.dispatch(operation_id="op-1", authorization_id="auth-1", actor=actor(),
            device_id="relay-01", action="turn_on", payload={},
            adapter=DeterministicIoTSimulator(device_secret="device-secret-at-least-16"),
            device_secret="device-secret-at-least-16")
    assert db.items == {}
    assert events == []


def test_iot_rejects_untrusted_actor_and_prevents_duplicate_physical_dispatch():
    db, events, service = setup()
    simulator = DeterministicIoTSimulator(device_secret="device-secret-at-least-16")
    with pytest.raises(IoTError, match="authorized"):
        service.dispatch(operation_id="op-1", authorization_id="auth-1",
            actor=actor("buyer"), device_id="relay-01", action="turn_on", payload={},
            adapter=simulator, device_secret="device-secret-at-least-16")
    service.dispatch(operation_id="op-1", authorization_id="auth-1", actor=actor(),
        device_id="relay-01", action="turn_on", payload={}, adapter=simulator,
        device_secret="device-secret-at-least-16")
    with pytest.raises(IoTError, match="already exists"):
        service.dispatch(operation_id="op-1", authorization_id="auth-1", actor=actor(),
            device_id="relay-01", action="turn_on", payload={}, adapter=simulator,
            device_secret="device-secret-at-least-16")
    assert len([e for e in events if e["event_type"] == "IOT_ACTUATION_DISPATCHED"]) == 1


def test_iot_device_return_signature_must_be_valid():
    db, events, service = setup()
    class Forged:
        def dispatch(self, command):
            return {"operation_id": command.operation_id, "command_id": command.idempotency_key,
                    "device_id": command.device_id, "nonce": "nonce-1",
                    "occurred_at": datetime.now(timezone.utc).isoformat(),
                    "sensor_state": "CONFIRMED", "signature": "not-a-valid-signature"}
    with pytest.raises(IoTError, match="signature is invalid"):
        service.dispatch(operation_id="op-1", authorization_id="auth-1", actor=actor(),
            device_id="relay-01", action="turn_on", payload={}, adapter=Forged(),
            device_secret="device-secret-at-least-16")
    intent = next(item for (op, key), item in db.items.items() if key.startswith("IOT#COMMAND#"))
    assert intent["status"]["S"] == "TELEMETRY_SIGNATURE_INVALID"
