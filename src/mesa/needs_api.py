"""Authenticated HTTP endpoints for human-governed needs."""
from __future__ import annotations

import json
from dataclasses import replace
from typing import Any, Mapping

from mesa.auth import AuthenticationError, actor_from_apigateway_event
from mesa.cors import default_cors_headers
from mesa.needs import NeedError, _assert_need_owner, change_criticality, complete_need, create_need, record_search_result
from mesa.passport import _reconstruct_chain, build_operation_passport
from mesa.needs_automation import NeedAutomationError, coordinate_need


def _response(status: int, payload: Mapping[str, Any]) -> dict[str, Any]:
    return {"statusCode": status, "headers": {"content-type": "application/json", "cache-control": "no-store", **default_cors_headers()},
            "body": json.dumps(payload, separators=(",", ":"), ensure_ascii=False)}


def _body(event: Mapping[str, Any]) -> dict[str, Any]:
    raw = event.get("body")
    if not isinstance(raw, str) or not raw:
        raise NeedError("A JSON request body is required.")
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise NeedError("Request body must be valid JSON.") from exc
    if not isinstance(value, dict):
        raise NeedError("Request body must be a JSON object.")
    return value


def create_need_endpoint(event: Mapping[str, Any], *, dynamodb: Any, table_name: str) -> dict[str, Any]:
    try:
        actor = actor_from_apigateway_event(event)
    except AuthenticationError:
        return _response(401, {"error": "authenticated_human_required"})
    try:
        body = _body(event)
        acting_as = body.get("acting_as")
        if acting_as is None:
            if actor.has_role("buyer") and actor.has_role("merchant_owner"):
                raise NeedError("acting_as must be buyer or merchant_owner for a multi-role account.")
            acting_as = actor.role
        if acting_as not in {"buyer", "merchant_owner"} or not actor.has_role(acting_as):
            raise NeedError("The selected acting_as role is not assigned to this account.")
        contextual_actor = replace(actor, role=acting_as)
        result = create_need(
            client=dynamodb, table_name=table_name, actor=contextual_actor,
            description=body.get("description"), quantity=body.get("quantity"),
            unit=body.get("unit"), criticality=body.get("criticality"),
            needed_by=body.get("needed_by"),
            currency=body.get("currency"),
            maximum_unit_price=body.get("maximum_unit_price"),
            preferences=body.get("preferences"),
            preference_mode=body.get("preference_mode", "PREFERRED"),
        )
    except NeedError as exc:
        return _response(400, {"error": "need_rejected", "detail": str(exc)})
    except Exception:
        return _response(409, {"error": "need_not_durably_created"})
    return _response(201, result)


def change_need_criticality_endpoint(event: Mapping[str, Any], *, dynamodb: Any, table_name: str) -> dict[str, Any]:
    try:
        actor = actor_from_apigateway_event(event)
    except AuthenticationError:
        return _response(401, {"error": "authenticated_human_required"})
    params = event.get("pathParameters")
    need_id = params.get("needId") if isinstance(params, dict) else None
    if not isinstance(need_id, str) or not need_id:
        return _response(400, {"error": "need_id_required"})
    try:
        body = _body(event)
        result = change_criticality(
            client=dynamodb, table_name=table_name, actor=actor,
            need_id=need_id, criticality=body.get("criticality"),
        )
    except NeedError as exc:
        return _response(409, {"error": "criticality_change_rejected", "detail": str(exc)})
    except Exception:
        return _response(409, {"error": "criticality_change_not_durably_completed"})
    return _response(200, result)


def complete_need_endpoint(event: Mapping[str, Any], *, dynamodb: Any, table_name: str) -> dict[str, Any]:
    try:
        actor = actor_from_apigateway_event(event)
    except AuthenticationError:
        return _response(401, {"error": "authenticated_human_required"})
    params = event.get("pathParameters")
    need_id = params.get("needId") if isinstance(params, dict) else None
    if not isinstance(need_id, str) or not need_id:
        return _response(400, {"error": "need_id_required"})
    try:
        body = _body(event)
        result = complete_need(
            client=dynamodb, table_name=table_name, actor=actor,
            need_id=need_id, evidence_reference=body.get("evidence_reference"),
        )
    except NeedError as exc:
        return _response(409, {"error": "need_completion_rejected", "detail": str(exc)})
    except Exception:
        return _response(409, {"error": "need_completion_not_durably_completed"})
    return _response(200, result)



def record_need_search_result_endpoint(event: Mapping[str, Any], *, dynamodb: Any, table_name: str) -> dict[str, Any]:
    """Record a search result from the authenticated human who owns the need."""
    try:
        actor = actor_from_apigateway_event(event)
    except AuthenticationError:
        return _response(401, {"error": "authenticated_human_required"})
    params = event.get("pathParameters")
    need_id = params.get("needId") if isinstance(params, dict) else None
    if not isinstance(need_id, str) or not need_id:
        return _response(400, {"error": "need_id_required"})
    try:
        body = _body(event)
        result = record_search_result(
            client=dynamodb, table_name=table_name, actor=actor,
            need_id=need_id, result=body.get("result"),
            evidence_reference=body.get("evidence_reference"),
        )
    except NeedError as exc:
        return _response(409, {"error": "search_result_rejected", "detail": str(exc)})
    except Exception:
        return _response(409, {"error": "search_result_not_durably_recorded"})
    return _response(200, result)



def list_needs_endpoint(event: Mapping[str, Any], *, dynamodb: Any, table_name: str) -> dict[str, Any]:
    """List only needs owned by the authenticated participant."""
    try:
        actor = actor_from_apigateway_event(event)
    except AuthenticationError:
        return _response(401, {"error": "authenticated_human_required"})
    try:
        result = dynamodb.query(
            TableName=table_name, IndexName="NeedOwnerIndex",
            KeyConditionExpression="need_owner_actor_id = :owner",
            ExpressionAttributeValues={":owner": {"S": actor.actor_id}},
            ScanIndexForward=False, Limit=50,
        )
        needs = []
        for item in result.get("Items", []):
            needs.append({
                "need_id": item.get("need_id", {}).get("S", ""),
                "operation_id": item.get("linked_operation_id", {}).get("S", ""),
                "operation_link_status": item.get("operation_link_status", {}).get("S", "NOT_LINKED"),
                "coordination_lane": item.get("coordination_lane", {}).get("S", "NOT_REPORTED"),
                "description": item.get("description", {}).get("S", ""),
                "quantity": item.get("quantity", {}).get("N", ""),
                "unit": item.get("unit", {}).get("S", ""),
                "criticality": item.get("criticality", {}).get("S", ""),
                "need_status": item.get("need_status", {}).get("S", ""),
                "search_status": item.get("search_status", {}).get("S", ""),
                "search_sla_status": item.get("search_sla_status", {}).get("S", "NOT_REPORTED"),
                "created_at": item.get("created_at", {}).get("S", ""),
                "search_deadline_at": item.get("search_deadline_at", {}).get("S", ""),
                "currency": item.get("currency", {}).get("S", ""),
                "maximum_unit_price": item.get("maximum_unit_price", {}).get("S", ""),
                "preferences": item.get("preferences", {}).get("S", ""),
                "preference_mode": item.get("preference_mode", {}).get("S", "PREFERRED"),
            })
    except Exception:
        return _response(503, {"error": "owned_need_list_not_available"})
    return _response(200, {"needs": needs, "count": len(needs), "epistemic_status": "OBSERVED"})


def coordinate_need_endpoint(
    event: Mapping[str, Any], *, dynamodb: Any, secrets_client: Any,
    table_name: str, model_gateway_secret_arn: str,
) -> dict[str, Any]:
    try:
        actor = actor_from_apigateway_event(event)
    except AuthenticationError:
        return _response(401, {"error": "authenticated_human_required"})
    params = event.get("pathParameters")
    need_id = params.get("needId") if isinstance(params, dict) else None
    if not isinstance(need_id, str) or not need_id:
        return _response(400, {"error": "need_id_required"})
    try:
        result = coordinate_need(
            client=dynamodb, table_name=table_name, secrets_client=secrets_client,
            model_gateway_secret_arn=model_gateway_secret_arn, need_id=need_id, actor=actor,
        )
    except NeedAutomationError as exc:
        message = str(exc)
        status = 503 if "credentials" in message.lower() or "gateway" in message.lower() else 409
        return _response(status, {"error": "need_coordination_unavailable", "detail": message})
    except Exception:
        return _response(503, {"error": "need_coordination_not_completed"})
    return _response(200, result)


def get_need_passport_endpoint(
    event: Mapping[str, Any], *, dynamodb: Any, table_name: str,
) -> dict[str, Any]:
    """Reconstruct the need's own event chain and agent execution history for its owner."""
    try:
        actor = actor_from_apigateway_event(event)
    except AuthenticationError:
        return _response(401, {"error": "authenticated_human_required"})
    params = event.get("pathParameters")
    need_id = params.get("needId") if isinstance(params, dict) else None
    if not isinstance(need_id, str) or not need_id:
        return _response(400, {"error": "need_id_required"})
    partition = f"NEED#{need_id}"
    try:
        state = dynamodb.get_item(
            TableName=table_name,
            Key={"operation_id": {"S": partition}, "record_key": {"S": "NEED_STATE"}},
            ConsistentRead=True,
        ).get("Item")
        head = dynamodb.get_item(
            TableName=table_name,
            Key={"operation_id": {"S": partition}, "record_key": {"S": "NEED_HEAD"}},
            ConsistentRead=True,
        ).get("Item")
        if not state or not head:
            return _response(404, {"error": "need_not_found"})
        _assert_need_owner(state, actor)
        items = []
        cursor = None
        while True:
            query = {
                "TableName": table_name,
                "KeyConditionExpression": "operation_id = :operation_id",
                "ExpressionAttributeValues": {":operation_id": {"S": partition}},
                "ConsistentRead": True,
                "Limit": 100,
            }
            if cursor:
                query["ExclusiveStartKey"] = cursor
            page = dynamodb.query(**query)
            items.extend(page.get("Items", []))
            cursor = page.get("LastEvaluatedKey")
            if not cursor:
                break
        event_records = [item for item in items if item.get("record_key", {}).get("S", "").startswith("EVENT#")]
        ordered, chain_status = _reconstruct_chain(event_records, head)
        events = ordered
        def decode(item: Mapping[str, Any]) -> dict[str, Any]:
            return {key: next(iter(value.values())) for key, value in item.items()
                    if isinstance(value, Mapping) and len(value) == 1}
        runs = [decode(item) for item in items if item.get("record_key", {}).get("S", "").startswith("AGENT_RUN#")]
        executions = [decode(item) for item in items if item.get("record_key", {}).get("S", "").startswith("AGENT_EXECUTION#")]
        handoffs = [decode(item) for item in items if item.get("record_key", {}).get("S", "").startswith("AGENT_HANDOFF#")]
        need = {
            "need_id": state.get("need_id", {}).get("S", need_id),
            "description": state.get("description", {}).get("S", ""),
            "quantity": state.get("quantity", {}).get("N", ""),
            "unit": state.get("unit", {}).get("S", ""),
            "criticality": state.get("criticality", {}).get("S", ""),
            "coordination_lane": state.get("coordination_lane", {}).get("S", ""),
            "need_status": state.get("need_status", {}).get("S", ""),
            "search_status": state.get("search_status", {}).get("S", ""),
            "linked_operation_id": state.get("linked_operation_id", {}).get("S", ""),
            "preferences": state.get("preferences", {}).get("S", ""),
            "preference_mode": state.get("preference_mode", {}).get("S", "PREFERRED"),
        }
    except NeedError as exc:
        return _response(403, {"error": "need_owner_access_required", "detail": str(exc)})
    except Exception:
        return _response(503, {"error": "need_passport_not_available"})
    linked = None
    if need.get("linked_operation_id"):
        try:
            passport = build_operation_passport(client=dynamodb, table_name=table_name, operation_id=need["linked_operation_id"])
            if actor.role == "buyer" and passport.get("state", {}).get("buyer_id") == actor.actor_id:
                linked = {key: passport.get(key) for key in ("event_chain_status", "events", "agent_runs", "agent_executions", "agent_handoffs")}
        except Exception:
            linked = None
    return _response(200, {
        "need": need, "chain_status": chain_status, "events": events, "linked_operation": linked,
        "agent_runs": runs, "agent_executions": executions, "agent_handoffs": handoffs,
        "epistemic_status": "OBSERVED" if chain_status == "VALID" else chain_status,
    })
