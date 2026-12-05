"""Authenticated HTTP endpoints for human-governed needs."""
from __future__ import annotations

import json
from typing import Any, Mapping

from mesa.auth import AuthenticationError, actor_from_apigateway_event
from mesa.needs import NeedError, change_criticality, complete_need, create_need


def _response(status: int, payload: Mapping[str, Any]) -> dict[str, Any]:
    return {"statusCode": status, "headers": {"content-type": "application/json", "cache-control": "no-store"},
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
        result = create_need(
            client=dynamodb, table_name=table_name, actor=actor,
            description=body.get("description"), quantity=body.get("quantity"),
            unit=body.get("unit"), criticality=body.get("criticality"),
            needed_by=body.get("needed_by"),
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
