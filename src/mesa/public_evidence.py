"""Selective, consent-gated public evidence receipts with strict field allowlisting."""
from __future__ import annotations
import hashlib, json, re
from datetime import datetime, timezone
from typing import Any, Mapping

PUBLIC_EVENT_TYPES = {
 "REQUEST_RECORDED": "Request recorded", "REQUEST_CREATED": "Request recorded", "BUYER_PAYMENT_AUTHORIZATION": "Human authorization", "AGENT_RUN_RECORDED": "Agent execution",
 "MERCHANT_OFFER_CONFIRMED": "Offer confirmed", "BUYER_PAYMENT_AUTHORIZED": "Human authorization",
 "PAYMENT_PROVIDER_VERIFIED": "Payment observed", "PAYMENT_ACCEPTED": "Payment observed", "PEY_PAYMENT_CONFIRMED": "Payment observed",
 "FULFILLMENT_CONFIRMED": "Fulfillment returned", "FULFILLED": "Fulfillment returned", "IOT_TELEMETRY_RETURNED": "IoT returned"
}
SAFE_AGENT_KEYS = {"agent_id", "agent_version", "provider", "model", "tool_names"}
REF_RE = re.compile(r"^MESA-[A-Z0-9]{8,32}$")

class PublicEvidenceError(ValueError): pass

def build_public_evidence_record(*, operation_id: str, reference: str, events: list[Mapping[str, Any]],
                                 chain_status: str, consent: Mapping[str, Any],
                                 published_at: datetime | None = None) -> dict[str, Any]:
    if not REF_RE.fullmatch(reference): raise PublicEvidenceError("Invalid public evidence reference.")
    if consent.get("authorized") is not True or not consent.get("authorized_at") or not consent.get("scope"):
        raise PublicEvidenceError("Explicit, scoped publication consent is required.")
    if consent.get("operation_id") != operation_id: raise PublicEvidenceError("Consent does not cover this operation.")
    if chain_status not in {"VALID", "NOT VERIFIED"}: raise PublicEvidenceError("Unsupported chain status.")
    timeline = []
    for event in events:
        kind = event.get("event_type")
        if kind not in PUBLIC_EVENT_TYPES: continue
        payload = event.get("payload") if isinstance(event.get("payload"), Mapping) else {}
        entry = {"event": PUBLIC_EVENT_TYPES[kind], "event_type": kind,
                 "timestamp": event.get("occurred_at"), "event_hash": event.get("event_hash")}
        if kind == "AGENT_RUN_RECORDED":
            executions = payload.get("executions", [])
            entry["agents"] = [{k: x[k] for k in SAFE_AGENT_KEYS if k in x}
                               for x in executions if isinstance(x, Mapping)]
        timeline.append(entry)
    canonical = json.dumps(timeline, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return {"reference": reference, "published_at": (published_at or datetime.now(timezone.utc)).isoformat(),
            "chain_integrity": chain_status,
            "integrity_scope_warning": "VALID confirms consistency of the recorded hash chain only; separately stored authorization records and external evidence are not cryptographically covered by that chain, and no chain proves external truth.",
            "timeline": timeline, "timeline_sha256": hashlib.sha256(canonical.encode()).hexdigest(),
            "publication_consent": {"authorized": True, "authorized_at": consent["authorized_at"],
                                    "scope": consent["scope"]},
            "private_fields_included": False}

def validate_public_record(record: Mapping[str, Any]) -> bool:
    forbidden = {"name","email","phone","address","bank_account","account_number","secret","prompt","request_text","buyer_id","merchant_id","actor_id"}
    def walk(value: Any) -> bool:
        if isinstance(value, Mapping):
            return not any(str(k).lower() in forbidden for k in value) and all(walk(v) for v in value.values())
        if isinstance(value, list): return all(walk(v) for v in value)
        return True
    return walk(record)
