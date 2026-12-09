"""Evidence-derived operational metrics. No synthetic defaults or agent-only completion."""
from __future__ import annotations
from datetime import datetime, timezone
from typing import Any, Iterable, Mapping

RESOLUTION_EVENTS = {"OPERATION_COMPLETED", "FULFILLMENT_CONFIRMED", "FULFILLMENT_RETURNED"}
PAYMENT_EVENTS = {"PAYMENT_CONFIRMED", "PEY_PAYMENT_CONFIRMED", "PAYMENT_PROVIDER_VERIFIED", "PAYMENT_ACCEPTED"}
AGENT_EVENTS = {"AGENT_RUN_RECORDED"}
REQUEST_EVENTS = {"OPERATION_CREATED", "REQUEST_RECORDED", "REQUEST_CREATED", "NEED_CREATED"}

def _payload(event: Mapping[str, Any]) -> Mapping[str, Any]:
    value = event.get("payload", {})
    return value if isinstance(value, Mapping) else {}

def _time(event: Mapping[str, Any]) -> datetime | None:
    raw = event.get("occurred_at") or event.get("created_at")
    if not isinstance(raw, str): return None
    try:
        value = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        return value.astimezone(timezone.utc) if value.tzinfo else None
    except ValueError: return None

def calculate_observatory(events: Iterable[Mapping[str, Any]], *, period_start: datetime | None = None,
                          period_end: datetime | None = None) -> dict[str, Any]:
    """Calculate metrics from supplied persisted events; callers must load event_log records."""
    rows = [e for e in events if isinstance(e, Mapping)]
    if period_start and (period_start.tzinfo is None or period_start.utcoffset() is None):
        raise ValueError("period_start must be timezone-aware")
    if period_end and (period_end.tzinfo is None or period_end.utcoffset() is None):
        raise ValueError("period_end must be timezone-aware")
    if period_start or period_end:
        rows = [e for e in rows if _time(e) and
                (not period_start or _time(e) >= period_start.astimezone(timezone.utc)) and
                (not period_end or _time(e) <= period_end.astimezone(timezone.utc))]
    by_operation: dict[str, list[Mapping[str, Any]]] = {}
    for event in rows:
        op = event.get("operation_id")
        if isinstance(op, str) and op: by_operation.setdefault(op, []).append(event)
    recorded = sum(any(e.get("event_type") in REQUEST_EVENTS for e in es) for es in by_operation.values())
    reconstructed = sum(any(e.get("event_type") == "PASSPORT_RECONSTRUCTION_VERIFIED" for e in es) for es in by_operation.values())
    valid_chains = sum(any(e.get("event_type") == "EVENT_CHAIN_VALIDATED" and _payload(e).get("chain_status") == "VALID" for e in es) for es in by_operation.values())
    verified_payments = sum(any(e.get("event_type") in PAYMENT_EVENTS and _payload(e).get("provider_status") in {"CONFIRMED", "SETTLED"} and _payload(e).get("signature_valid") is True for e in es) for es in by_operation.values())
    latencies = []
    for es in by_operation.values():
        starts = [_time(e) for e in es if e.get("event_type") in REQUEST_EVENTS]
        ends = [_time(e) for e in es if e.get("event_type") in RESOLUTION_EVENTS]
        starts, ends = [x for x in starts if x], [x for x in ends if x]
        if starts and ends and max(ends) >= min(starts): latencies.append((max(ends)-min(starts)).total_seconds())
    agent_actions = [e for e in rows if e.get("event_type") in AGENT_EVENTS]
    agent_verified = sum(bool(_payload(e).get("observed_evidence_refs")) for e in agent_actions)
    incomplete = sum(any(e.get("event_type") == "EVIDENCE_COMPLETENESS" and _payload(e).get("complete") is False for e in es) for es in by_operation.values())
    revoked = sum(e.get("event_type") in {"AUTHORIZATION_REVOKED", "AUTHORIZATION_EXPIRED"} for e in rows)
    discrepancies = sum(e.get("event_type") == "OUTCOME_DISCREPANCY_OBSERVED" for e in rows)
    iot_signed = sum(e.get("event_type") == "IOT_TELEMETRY_RETURNED" and _payload(e).get("signature_valid") is True for e in rows)
    def metric(value: Any, denominator: int, definition: str, source: str, evidence_count: int) -> dict[str, Any]:
        return {"value": value, "definition": definition, "source": source, "period": {
            "start": period_start.isoformat() if period_start else "ALL_AVAILABLE",
            "end": period_end.isoformat() if period_end else "NOW"},
            "denominator": denominator, "evidence_status": "OBSERVED" if evidence_count else "NOT_OBSERVED"}
    return {"source": "persisted event_log records", "operation_count": len(by_operation), "metrics": {
        "operations_recorded": metric(recorded, len(by_operation), "Distinct operations with a persisted request/need event.", "event_log: request events", sum(e.get("event_type") in REQUEST_EVENTS for e in rows)),
        "reconstructed": metric(reconstructed, len(by_operation), "Distinct operations with a persisted verified passport reconstruction event.", "event_log: PASSPORT_RECONSTRUCTION_VERIFIED", sum(e.get("event_type") == "PASSPORT_RECONSTRUCTION_VERIFIED" for e in rows)),
        "valid_event_chains": metric(valid_chains, len(by_operation), "Distinct operations with an explicit VALID chain-validation event.", "event_log: EVENT_CHAIN_VALIDATED", sum(e.get("event_type") == "EVENT_CHAIN_VALIDATED" for e in rows)),
        "verified_payments": metric(verified_payments, len(by_operation), "Distinct operations with signed provider confirmation and confirmed/settled provider status.", "persisted PAYMENT#TX# records accepted only after signed Pey webhook verification and direct Pey read-back", sum(e.get("event_type") in PAYMENT_EVENTS for e in rows)),
        "mean_resolution_seconds": metric(sum(latencies)/len(latencies) if latencies else None, len(latencies), "Mean request-to-resolution duration; unresolved operations excluded.", "event_log timestamps", len(latencies)),
        "incomplete_evidence_operations": metric(incomplete, len(by_operation), "Distinct operations with an explicit incomplete-evidence diagnostic.", "event_log: EVIDENCE_COMPLETENESS", sum(e.get("event_type") == "EVIDENCE_COMPLETENESS" for e in rows)),
        "agent_actions_with_verifiable_outcome": metric(agent_verified, len(agent_actions), "Agent run records carrying observed evidence references; an agent response alone does not qualify.", "event_log: AGENT_RUN_RECORDED", len(agent_actions)),
        "revoked_or_expired_authorizations": metric(revoked, len(rows), "Persisted revocation or expiry events.", "persisted authorization revocation/expiry records and event_log", sum(e.get("event_type") in {"AUTHORIZATION_REVOKED", "AUTHORIZATION_EXPIRED"} for e in rows)),
        "observed_outcome_discrepancies": metric(discrepancies, len(by_operation), "Persisted discrepancies between declared and observed outcomes.", "event_log: OUTCOME_DISCREPANCY_OBSERVED", sum(e.get("event_type") == "OUTCOME_DISCREPANCY_OBSERVED" for e in rows)),
        "signed_iot_returns": metric(iot_signed, sum(e.get("event_type") == "IOT_TELEMETRY_RETURNED" for e in rows), "IoT returns whose signature validation is explicitly true.", "event_log: IOT_TELEMETRY_RETURNED", sum(e.get("event_type") == "IOT_TELEMETRY_RETURNED" for e in rows))
    }}
