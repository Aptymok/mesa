"""Closed-loop IoT actuation with payment/authority gates and signed telemetry RETURN."""
from __future__ import annotations

import hashlib
import hmac
import json
import socket
import ssl
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Mapping
from uuid import uuid4

from mesa.connector_hub import validate_public_https_url
from mesa.reality_controls import sanitize_trace


class IoTError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class IoTCommand:
    operation_id: str
    authorization_id: str
    agent_id: str
    device_id: str
    action: str
    payload: Mapping[str, Any]
    idempotency_key: str


class IoTAdapter:
    def dispatch(self, command: IoTCommand) -> Mapping[str, Any]:
        raise NotImplementedError


def _canonical(value: Mapping[str, Any]) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode("utf-8")


def sign_telemetry(payload: Mapping[str, Any], secret: str) -> str:
    return hmac.new(secret.encode("utf-8"), _canonical(payload), hashlib.sha256).hexdigest()


def verify_telemetry(payload: Mapping[str, Any], signature: str, secret: str) -> bool:
    return hmac.compare_digest(sign_telemetry(payload, secret), signature)


class DeterministicIoTSimulator(IoTAdapter):
    """Safe demo adapter. A deterministic acknowledgement is generated once per command."""

    def __init__(self, *, device_secret: str, clock: Callable[[], datetime] | None = None):
        if len(device_secret) < 16:
            raise ValueError("IoT device signing secret must contain at least 16 characters.")
        self.secret = device_secret
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.acks: dict[str, Mapping[str, Any]] = {}

    def dispatch(self, command: IoTCommand) -> Mapping[str, Any]:
        if command.idempotency_key in self.acks:
            return self.acks[command.idempotency_key]
        telemetry = {
            "operation_id": command.operation_id,
            "command_id": command.idempotency_key,
            "device_id": command.device_id,
            "event": "ACTUATION_ACKNOWLEDGED",
            "sensor_state": "CONFIRMED",
            "relay_state": "ON",
            "nonce": hashlib.sha256((command.idempotency_key + ":simulator").encode()).hexdigest()[:32],
            "occurred_at": self.clock().astimezone(timezone.utc).isoformat(),
            "simulator": True,
        }
        result = {**telemetry, "signature": sign_telemetry(telemetry, self.secret)}
        self.acks[command.idempotency_key] = result
        return result


class WebhookIoTAdapter(IoTAdapter):
    """HTTP webhook bridge. The remote device/bridge must return signed telemetry."""

    def __init__(self, *, endpoint: str, bearer_token: str, device_secret: str,
                 timeout_seconds: float = 8.0, opener: Any = None):
        normalized, _ = validate_public_https_url(endpoint)
        if not bearer_token or len(device_secret) < 16:
            raise ValueError("IoT webhook credentials are incomplete.")
        if timeout_seconds <= 0 or timeout_seconds > 30:
            raise ValueError("IoT webhook timeout must be between 0 and 30 seconds.")
        self.endpoint = normalized
        self.token = bearer_token
        self.secret = device_secret
        self.timeout = timeout_seconds
        self.opener = opener or urllib.request.build_opener(_NoRedirect())

    def dispatch(self, command: IoTCommand) -> Mapping[str, Any]:
        body = {
            "operation_id": command.operation_id,
            "authorization_id": command.authorization_id,
            "agent_id": command.agent_id,
            "device_id": command.device_id,
            "action": command.action,
            "payload": dict(command.payload),
            "idempotency_key": command.idempotency_key,
        }
        request = urllib.request.Request(
            self.endpoint, data=_canonical(body),
            headers={"Content-Type": "application/json", "Accept": "application/json",
                     "Authorization": "Bearer " + self.token,
                     "Idempotency-Key": command.idempotency_key,
                     "X-MESA-Signature": sign_telemetry(body, self.secret)},
            method="POST",
        )
        try:
            response = self.opener.open(request, timeout=self.timeout)
            raw = response.read(65537)
        except urllib.error.HTTPError as exc:
            raise IoTError(f"IoT bridge returned HTTP {exc.code}.") from exc
        except (urllib.error.URLError, TimeoutError, socket.timeout, OSError, ssl.SSLError) as exc:
            raise IoTError("IoT bridge outcome is unknown; reconcile device state before retrying.") from exc
        if len(raw) > 65536:
            raise IoTError("IoT telemetry response exceeds the 64 KB limit.")
        try:
            decoded = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise IoTError("IoT bridge returned invalid telemetry JSON.") from exc
        if not isinstance(decoded, dict):
            raise IoTError("IoT telemetry response must be an object.")
        return decoded


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class IoTActuator:
    """Persists intent, dispatch event and verified device RETURN without blind retries."""

    ALLOWED_AGENT_ROLES = frozenset({"fulfillment_executor", "exception_resolver"})

    def __init__(self, *, dynamodb: Any, table_name: str,
                 authority_loader: Callable[[str, str], Mapping[str, Any]],
                 append_event: Callable[..., Any],
                 clock: Callable[[], datetime] | None = None):
        self.db = dynamodb
        self.table = table_name
        self.authority_loader = authority_loader
        self.append_event = append_event
        self.clock = clock or (lambda: datetime.now(timezone.utc))

    def dispatch(self, *, operation_id: str, authorization_id: str, actor: Any,
                 device_id: str, action: str, payload: Mapping[str, Any],
                 adapter: IoTAdapter, device_secret: str) -> dict[str, Any]:
        if not any(actor.has_role(role) for role in self.ALLOWED_AGENT_ROLES):
            raise IoTError("Only an authorized fulfillment or exception-resolution agent may actuate IoT.")
        if not device_id or len(device_id) > 128 or not action or len(action) > 80:
            raise IoTError("Device identity or action is invalid.")
        authority = self.authority_loader(operation_id, authorization_id)
        if (authority.get("operation_status") != "PAID"
                or authority.get("payment_status") != "PAID"
                or authority.get("authorization_active") is not True
                or authority.get("authorization_id") != authorization_id):
            raise IoTError("Actuation requires observed payment and an active matching buyer authorization.")
        idempotency_key = hashlib.sha256(
            f"mesa:iot:{operation_id}:{authorization_id}:{device_id}:{action}".encode()
        ).hexdigest()
        intent_key = f"IOT#COMMAND#{idempotency_key}"
        try:
            self.db.put_item(TableName=self.table, Item={
                "operation_id": {"S": operation_id}, "record_key": {"S": intent_key},
                "idempotency_key": {"S": idempotency_key}, "authorization_id": {"S": authorization_id},
                "device_id": {"S": device_id}, "action": {"S": action},
                "agent_id": {"S": actor.actor_id}, "status": {"S": "DISPATCH_PENDING"},
                "created_at": {"S": self.clock().astimezone(timezone.utc).isoformat()},
                "epistemic_status": {"S": "DECLARED"},
            }, ConditionExpression="attribute_not_exists(operation_id) AND attribute_not_exists(record_key)")
        except Exception as exc:
            raise IoTError("An IoT command already exists or its persistence is uncertain; do not dispatch again.") from exc
        command = IoTCommand(operation_id, authorization_id, actor.actor_id,
                             device_id, action, dict(payload), idempotency_key)
        input_hash = hashlib.sha256(_canonical({
            "device_id": device_id, "action": action, "payload": dict(payload),
            "authorization_id": authorization_id, "agent_id": actor.actor_id,
        })).hexdigest()
        self.append_event(operation_id=operation_id, event_type="IOT_ACTUATION_DISPATCHED",
                          actor_id=actor.actor_id, payload=sanitize_trace({
                              "device_id": device_id, "action": action, "payload": dict(payload),
                              "input_sha256": input_hash, "idempotency_key": idempotency_key,
                              "authorization_id": authorization_id, "agent_id": actor.actor_id,
                          }))
        try:
            telemetry = dict(adapter.dispatch(command))
        except Exception as exc:
            self.db.update_item(TableName=self.table,
                Key={"operation_id": {"S": operation_id}, "record_key": {"S": intent_key}},
                UpdateExpression="SET #status = :unknown",
                ExpressionAttributeNames={"#status": "status"},
                ExpressionAttributeValues={":unknown": {"S": "OUTCOME_UNKNOWN"}})
            raise IoTError("IoT dispatch outcome is unknown; inspect device telemetry before any retry.") from exc
        signature = telemetry.pop("signature", None)
        if not isinstance(signature, str) or not verify_telemetry(telemetry, signature, device_secret):
            self.db.update_item(TableName=self.table,
                Key={"operation_id": {"S": operation_id}, "record_key": {"S": intent_key}},
                UpdateExpression="SET #status = :invalid",
                ExpressionAttributeNames={"#status": "status"},
                ExpressionAttributeValues={":invalid": {"S": "TELEMETRY_SIGNATURE_INVALID"}})
            raise IoTError("Device telemetry signature is invalid; RETURN is not accepted.")
        valid_ack = telemetry.get("event") in {
            "ACTUATION_ACKNOWLEDGED", "BUTTON_CONFIRMED", "SENSOR_CONFIRMED", "RELAY_CONFIRMED"
        }
        has_physical_state = any(
            telemetry.get(field) is not None for field in ("button_state", "sensor_state", "relay_state")
        )
        if (telemetry.get("operation_id") != operation_id
                or telemetry.get("command_id") != idempotency_key
                or telemetry.get("device_id") != device_id
                or not telemetry.get("nonce") or not telemetry.get("occurred_at")
                or not valid_ack or not has_physical_state):
            raise IoTError("Device telemetry does not contain a matching physical acknowledgement.")
        try:
            occurred = datetime.fromisoformat(str(telemetry["occurred_at"]).replace("Z", "+00:00"))
        except ValueError as exc:
            raise IoTError("Device telemetry timestamp is invalid.") from exc
        if occurred.tzinfo is None or abs(self.clock() - occurred.astimezone(timezone.utc)) > timedelta(minutes=5):
            raise IoTError("Device telemetry timestamp is outside the accepted five-minute window.")
        nonce_key = f"IOT#NONCE#{telemetry['nonce']}"
        self.db.put_item(TableName=self.table, Item={
            "operation_id": {"S": f"DEVICE#{device_id}"}, "record_key": {"S": nonce_key},
            "command_id": {"S": idempotency_key}, "received_at": {"S": self.clock().isoformat()},
        }, ConditionExpression="attribute_not_exists(operation_id) AND attribute_not_exists(record_key)")
        return_hash = hashlib.sha256(_canonical(telemetry)).hexdigest()
        safe_telemetry = sanitize_trace(telemetry)
        self.append_event(operation_id=operation_id, event_type="IOT_TELEMETRY_RETURNED",
                          actor_id="device:" + device_id, payload=sanitize_trace({
                              **telemetry, "device_signature": signature,
                              "signature_verified": True, "authorization_id": authorization_id,
                              "return_sha256": return_hash,
                          }))
        self.db.update_item(TableName=self.table,
            Key={"operation_id": {"S": operation_id}, "record_key": {"S": intent_key}},
            UpdateExpression="SET #status = :returned, telemetry_json = :telemetry, telemetry_signature = :signature, input_sha256 = :input_hash, return_sha256 = :return_hash",
            ExpressionAttributeNames={"#status": "status"},
            ExpressionAttributeValues={
                ":returned": {"S": "RETURN_OBSERVED"},
                ":telemetry": {"S": json.dumps(safe_telemetry, sort_keys=True)},
                ":signature": {"S": signature},
                ":input_hash": {"S": input_hash},
                ":return_hash": {"S": return_hash},
            })
        return {"status": "RETURN_OBSERVED", "idempotency_key": idempotency_key,
                "telemetry": telemetry, "signature_verified": True}
