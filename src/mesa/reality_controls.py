"""Privacy, retention and completeness controls for MESA Reality Passports.

These controls supplement the existing event hash chain. They do not treat a
valid hash as proof that an external claim is true.
"""
from __future__ import annotations

import re
from calendar import monthrange
from datetime import datetime, timezone
from typing import Any, Mapping
from uuid import uuid4

_SECRET_KEY = re.compile(
    r"(?:api[_-]?key|access[_-]?token|refresh[_-]?token|client[_-]?secret|"
    r"webhook[_-]?secret|password|authorization|private[_-]?key|credential)",
    re.IGNORECASE,
)
_SECRET_TEXT = re.compile(
    r"(?i)(?:bearer\s+)[A-Za-z0-9._~+/=-]+|"
    r"[\"']?(?:api[_-]?key|access[_-]?token|refresh[_-]?token|client[_-]?secret|webhook[_-]?secret|password|authorization)[\"']?\s*[:=]\s*[\"']?[^\s,\"';}]+|"
    r"((?:sk|pk|whsec|shpat|ck|cs)_[A-Za-z0-9_-]{12,})"
)
_EMAIL = re.compile(r"(?i)\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b")
_CONTACT_KEY = re.compile(r"(?:phone|mobile|telephone|tel(?:ephone)?_number|contact_number)", re.IGNORECASE)


def sanitize_trace(value: Any, *, key: str = "") -> Any:
    """Return JSON-safe trace data with credential-like values redacted."""
    if _SECRET_KEY.search(key):
        return "[REDACTED]"
    if _CONTACT_KEY.search(key):
        return "[REDACTED_CONTACT]"
    if isinstance(value, Mapping):
        return {str(k): sanitize_trace(v, key=str(k)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [sanitize_trace(item) for item in value]
    if isinstance(value, str):
        text = _SECRET_TEXT.sub("[REDACTED]", value)
        return _EMAIL.sub("[REDACTED_EMAIL]", text)
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return str(value)


def trace_envelope(
    *,
    user_id: str,
    user_role: str,
    agent_id: str | None = None,
    agent_version: str | None = None,
    agent_responsibility: str | None = None,
    model_provider: str | None = None,
    model_name: str | None = None,
    model_version: str | None = None,
    prompt_input: Any = None,
    response_output: Any = None,
    tools: Any = None,
    mcp: Any = None,
    store: Any = None,
    decision: Any = None,
) -> dict[str, Any]:
    """Build a structured, sanitized provenance envelope; absent values stay absent."""
    if not user_id or not user_role:
        raise ValueError("user_id and user_role are required")
    data = {
        "user": {"id": user_id, "role": user_role},
        "agent": {"id": agent_id, "version": agent_version,
                  "responsibility": agent_responsibility} if agent_id else None,
        "model": {"provider": model_provider, "name": model_name,
                  "version": model_version} if model_provider or model_name else None,
        "prompt_input": prompt_input,
        "response_output": response_output,
        "tools": tools,
        "mcp": mcp,
        "store": store,
        "decision": decision,
    }
    return sanitize_trace({k: v for k, v in data.items() if v is not None})


def add_months(value: datetime, months: int) -> datetime:
    """Calendar-month arithmetic; preserves UTC and clamps end-of-month dates."""
    if months < 0:
        raise ValueError("months must not be negative")
    if value.tzinfo is None:
        raise ValueError("value must be timezone-aware")
    total = value.year * 12 + value.month - 1 + months
    year, month0 = divmod(total, 12)
    month = month0 + 1
    day = min(value.day, monthrange(year, month)[1])
    return value.replace(year=year, month=month, day=day).astimezone(timezone.utc)


def retention_record(created_at: datetime, *, retention_months: int = 6) -> dict[str, str]:
    if retention_months < 6:
        raise ValueError("MESA evidence retention cannot be shorter than six months")
    expires = add_months(created_at, retention_months)
    return {
        "created_at": created_at.astimezone(timezone.utc).isoformat(),
        "retention_until": expires.isoformat(),
        "retention_months": str(retention_months),
        "retention_policy": "MINIMUM_SIX_CALENDAR_MONTHS",
    }


def passport_access_decision(principal: Mapping[str, Any], passport: Mapping[str, Any]) -> bool:
    """Allow admins or authenticated participants explicitly bound to this operation."""
    roles = principal.get("roles") or ()
    if isinstance(roles, str):
        roles = (roles,)
    if "evidence_admin" in roles:
        return True
    actor_id = principal.get("actor_id")
    if not actor_id:
        return False
    participants = set(passport.get("participant_ids") or ())
    participants.update(
        value for value in (
            passport.get("buyer_id"), passport.get("merchant_id"),
            passport.get("merchant_owner_actor_id"),
        ) if value
    )
    return actor_id in participants and bool(set(roles).intersection(
        {"buyer", "merchant_owner", "participant"}
    ))


def access_audit_record(*, actor_id: str, roles: Any, operation_id: str,
                        decision: str, occurred_at: datetime) -> dict[str, Any]:
    if decision not in {"ALLOW", "DENY"}:
        raise ValueError("decision must be ALLOW or DENY")
    if occurred_at.tzinfo is None:
        raise ValueError("occurred_at must be timezone-aware")
    return sanitize_trace({
        "actor_id": actor_id, "roles": list(roles) if not isinstance(roles, str) else [roles],
        "operation_id": operation_id, "decision": decision,
        "occurred_at": occurred_at.astimezone(timezone.utc).isoformat(),
        "event_type": "PASSPORT_ACCESS_AUDITED",
    })



def persist_passport_access_audit(*, client: Any, table_name: str, actor_id: str,
                                  roles: Any, operation_id: str, decision: str,
                                  occurred_at: datetime | None = None) -> dict[str, Any]:
    """Persist each allow/deny attempt in an operation-scoped audit partition."""
    instant = occurred_at or datetime.now(timezone.utc)
    record = access_audit_record(
        actor_id=actor_id, roles=roles, operation_id=operation_id,
        decision=decision, occurred_at=instant,
    )
    audit_id = str(uuid4())
    client.put_item(
        TableName=table_name,
        Item={
            "operation_id": {"S": f"ACCESS_AUDIT#{operation_id}"},
            "record_key": {"S": f"PASSPORT#{instant.astimezone(timezone.utc).isoformat()}#{audit_id}"},
            "audit_id": {"S": audit_id},
            "actor_id": {"S": actor_id},
            "roles_json": {"S": __import__("json").dumps(record["roles"], separators=(",", ":"))},
            "target_operation_id": {"S": operation_id},
            "decision": {"S": decision},
            "occurred_at": {"S": record["occurred_at"]},
            "event_type": {"S": "PASSPORT_ACCESS_AUDITED"},
            "epistemic_status": {"S": "OBSERVED"},
        },
        ConditionExpression="attribute_not_exists(operation_id) AND attribute_not_exists(record_key)",
    )
    return {"audit_id": audit_id, "decision": decision, "occurred_at": record["occurred_at"]}


def completeness_diagnostics(events: list[Mapping[str, Any]], *, operation_status: str | None = None,
                             chain_status: str = "NOT_CHECKED") -> dict[str, Any]:
    """Detect lifecycle evidence gaps and impossible completion claims without inventing facts."""
    types = [str(event.get("event_type", "")).upper() for event in events]
    joined = " ".join(types)
    missing: list[str] = []
    contradictions: list[str] = []
    if chain_status not in {"VALID", "NOT_CHECKED"}:
        contradictions.append(f"EVENT_CHAIN_{chain_status}")
    if operation_status in {"IN_FULFILLMENT", "COMPLETED"} and not any(
        "FULFILLMENT" in item and ("START" in item or "INTENT" in item or "EXECUT" in item)
        for item in types
    ):
        missing.append("AUTHORIZED_FULFILLMENT_EXECUTOR_EVENT")
    if operation_status == "COMPLETED":
        if not any("PROVIDER" in item and ("FULFILL" in item or "ORDER" in item) for item in types):
            missing.append("PROVIDER_FULFILLMENT_REPORT")
        if not any("BUYER" in item and ("EVIDENCE" in item or "CONFIRM" in item) for item in types):
            missing.append("BUYER_OWN_EVIDENCE_CONFIRMATION")
        if missing:
            contradictions.append("COMPLETED_WITHOUT_REQUIRED_FULFILLMENT_EVIDENCE")
    return {
        "chain_status": chain_status,
        "missing_required_events": sorted(set(missing)),
        "contradictions": sorted(set(contradictions)),
        "completeness_status": "CONTRADICTED" if contradictions else ("INCOMPLETE" if missing else "NOT_ASSESSED"),
        "event_count": len(events),
    }
