"""HTTP adapters for private metrics and public receipts."""
from __future__ import annotations
import json, uuid
from datetime import datetime, timezone
from typing import Any, Mapping
from mesa.auth import AuthenticationError, actor_from_apigateway_event
from mesa.observatory import calculate_observatory
from mesa.public_evidence import build_public_evidence_record, validate_public_record, PublicEvidenceError
from mesa.passport import OperationNotFound, build_operation_passport

def response(status: int, payload: Mapping[str, Any]) -> dict[str, Any]:
    return {"statusCode": status, "headers": {"content-type":"application/json","cache-control":"no-store","access-control-allow-origin":"*","vary":"Origin"}, "body": json.dumps(payload,separators=(",",":"),ensure_ascii=False)}

def scan_all(client: Any, table_name: str) -> list[dict[str, Any]]:
    items=[]; kwargs={"TableName":table_name}
    while True:
        page=client.scan(**kwargs); items.extend(page.get("Items",[])); key=page.get("LastEvaluatedKey")
        if not key: break
        kwargs["ExclusiveStartKey"]=key
    return items

def sval(item: Mapping[str, Any], key: str) -> str:
    value=item.get(key,{})
    return value.get("S","") if isinstance(value,Mapping) else ""

def decode_event(item: Mapping[str, Any]) -> dict[str, Any] | None:
    key=sval(item,"record_key")
    operation=sval(item,"operation_id")
    if key.startswith("EVENT#"):
        try: payload=json.loads(sval(item,"payload_json") or "{}")
        except json.JSONDecodeError: payload={}
        return {"operation_id":operation,"event_type":sval(item,"event_type"),"occurred_at":sval(item,"occurred_at"),"event_hash":sval(item,"event_hash"),"payload":payload if isinstance(payload,dict) else {}}
    if key.startswith("PAYMENT#TX#") and sval(item,"classification")=="ACCEPTED" and sval(item,"status")=="PAID" and sval(item,"epistemic_status")=="OBSERVED":
        return {"operation_id":operation,"event_type":"PAYMENT_PROVIDER_VERIFIED","occurred_at":sval(item,"observed_at"),"event_hash":None,"payload":{"provider_status":"SETTLED","signature_valid":True,"evidence_source":"signed Pey webhook plus direct Pey transaction read-back"}}
    if key.startswith("AUTH_REVOCATION#"):
        return {"operation_id":operation,"event_type":"AUTHORIZATION_REVOKED","occurred_at":sval(item,"revoked_at"),"event_hash":None,"payload":{"evidence_source":"persisted buyer authorization revocation record"}}
    return None

def observatory_endpoint(event: Mapping[str, Any], *, dynamodb: Any, table_name: str) -> dict[str, Any]:
    try: actor_from_apigateway_event(event)
    except AuthenticationError: return response(401,{"error":"authenticated_participant_required"})
    events=[decoded for item in scan_all(dynamodb,table_name) if (decoded:=decode_event(item))]
    return response(200,calculate_observatory(events))

def publish_endpoint(event: Mapping[str, Any], *, dynamodb: Any, table_name: str) -> dict[str, Any]:
    try: actor=actor_from_apigateway_event(event)
    except AuthenticationError: return response(401,{"error":"authenticated_participant_required"})
    operation_id=(event.get("pathParameters") or {}).get("operationId")
    try:
        body=json.loads(event.get("body") or "{}")
        if not isinstance(body,dict) or body.get("authorized") is not True or body.get("scope") != "causal timeline, timestamps and hashes": return response(400,{"error":"explicit_scoped_publication_consent_required"})
        passport=build_operation_passport(client=dynamodb,table_name=table_name,operation_id=operation_id)
        state=passport.get("state",{})
        if actor.actor_id not in {state.get("buyer_id"),state.get("merchant_owner_actor_id")}: return response(403,{"error":"operation_participant_required"})
        consent={"authorized":True,"authorized_at":datetime.now(timezone.utc).isoformat(),"scope":body["scope"],"operation_id":operation_id}
        ref="MESA-"+uuid.uuid4().hex[:12].upper()
        public_events=list(passport.get("events",[]))
        for authorization in passport.get("buyer_authorizations",[]):
            public_events.append({"event_type":"BUYER_PAYMENT_AUTHORIZATION","occurred_at":authorization.get("authorized_at"),"event_hash":None,"payload":{}})
        for payment in passport.get("payments",[]):
            public_events.append({"event_type":"PAYMENT_ACCEPTED","occurred_at":payment.get("observed_at"),"event_hash":None,"payload":{}})
        for receipt in passport.get("fulfillment_receipts",[]):
            public_events.append({"event_type":"FULFILLED","occurred_at":receipt.get("observed_at"),"event_hash":None,"payload":{}})
        record=build_public_evidence_record(operation_id=operation_id,reference=ref,events=public_events,chain_status=("VALID" if passport.get("event_chain_status") == "VALID" else "NOT VERIFIED"),consent=consent)
        if not validate_public_record(record): return response(500,{"error":"public_redaction_validation_failed"})
        dynamodb.put_item(TableName=table_name,Item={"operation_id":{"S":"PUBLIC_EVIDENCE"},"record_key":{"S":"PUBLIC#"+ref},"public_reference":{"S":ref},"record_json":{"S":json.dumps(record,sort_keys=True,separators=(",",":"),ensure_ascii=False)},"published_at":{"S":record["published_at"]},"publication_status":{"S":"PUBLISHED"}},ConditionExpression="attribute_not_exists(operation_id) AND attribute_not_exists(record_key)")
        return response(201,{"reference":ref,"publication_status":"PUBLISHED","record":record})
    except OperationNotFound: return response(404,{"error":"operation_not_found"})
    except (PublicEvidenceError,ValueError,KeyError,json.JSONDecodeError) as exc: return response(400,{"error":"publication_rejected","detail":str(exc)})
    except Exception: return response(503,{"error":"publication_not_durably_completed"})

def public_endpoint(event: Mapping[str, Any], *, dynamodb: Any, table_name: str, reference: str) -> dict[str, Any]:
    if not isinstance(reference,str) or not reference.startswith("MESA-"): return response(400,{"error":"invalid_public_reference"})
    try:
        result=dynamodb.get_item(TableName=table_name,Key={"operation_id":{"S":"PUBLIC_EVIDENCE"},"record_key":{"S":"PUBLIC#"+reference}},ConsistentRead=True)
        item=result.get("Item")
        if not item or sval(item,"publication_status")!="PUBLISHED": return response(404,{"error":"public_record_not_found"})
        record=json.loads(sval(item,"record_json"))
        if not validate_public_record(record): return response(500,{"error":"public_record_safety_check_failed"})
        return response(200,record)
    except Exception: return response(503,{"error":"public_evidence_store_unavailable"})