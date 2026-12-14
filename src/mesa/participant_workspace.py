"""Private participant profile and bounded merchant offer history."""
from __future__ import annotations

import json
from datetime import date, datetime, timezone
from typing import Any, Mapping

from mesa.auth import AuthenticationError, actor_from_apigateway_event
from mesa.cors import default_cors_headers


def _response(code, body):
    return {"statusCode": code, "headers": {"content-type": "application/json",
            "cache-control": "no-store", **default_cors_headers()},
            "body": json.dumps(body, ensure_ascii=False, separators=(",", ":"))}


def _s(item, name):
    return item.get(name, {}).get("S", "")


def profile_endpoint(event: Mapping[str, Any], *, dynamodb: Any, table_name: str):
    try:
        actor = actor_from_apigateway_event(event)
    except AuthenticationError:
        return _response(401, {"error": "authenticated_human_required"})
    key = {"operation_id": {"S": "PROFILE#" + actor.actor_id}, "record_key": {"S": "PROFILE"}}
    fields = ("given_name", "family_name", "birth_date", "display_name")
    if event.get("httpMethod") == "PUT":
        try:
            body = json.loads(event.get("body") or "{}")
            if not isinstance(body, dict) or set(body) - set(fields):
                raise ValueError()
            values = {}
            for field in fields:
                value = body.get(field, "")
                if not isinstance(value, str) or len(value) > 100 or any(ord(c) < 32 for c in value):
                    raise ValueError()
                values[field] = value.strip()
            if values["birth_date"]:
                birthday = date.fromisoformat(values["birth_date"])
                today = datetime.now(timezone.utc).date()
                if birthday > today or birthday.year < today.year - 130:
                    raise ValueError()
        except (ValueError, TypeError):
            return _response(400, {"error": "invalid_profile_fields"})
        try:
            dynamodb.put_item(TableName=table_name, Item={**key,
                **{field: {"S": value} for field, value in values.items()},
                "updated_at": {"S": datetime.now(timezone.utc).isoformat()}},
                ConditionExpression="attribute_not_exists(operation_id) OR record_key = :profile",
                ExpressionAttributeValues={":profile": {"S": "PROFILE"}})
        except Exception:
            return _response(503, {"error": "profile_not_saved"})
    try:
        item = dynamodb.get_item(TableName=table_name, Key=key, ConsistentRead=True).get("Item") or {}
    except Exception:
        return _response(503, {"error": "profile_not_available"})
    profile = {field: _s(item, field) for field in fields}
    age = None
    if profile["birth_date"]:
        try:
            birthday = date.fromisoformat(profile["birth_date"])
            today = datetime.now(timezone.utc).date()
            age = today.year - birthday.year - ((today.month, today.day) < (birthday.month, birthday.day))
        except ValueError:
            pass
    return _response(200, {"profile": profile, "email": actor.contact_reference,
        "roles": sorted(actor.roles or {actor.role}), "age": age,
        "profile_status": "SELF_DECLARED" if item else "NOT_PROVIDED",
        "updated_at": _s(item, "updated_at")})


def merchant_sales_endpoint(event: Mapping[str, Any], *, dynamodb: Any, table_name: str):
    """Owner-only, paged offer history; a confirmed offer is not a sale."""
    try:
        actor = actor_from_apigateway_event(event)
    except AuthenticationError:
        return _response(401, {"error": "authenticated_human_required"})
    if not actor.has_role("merchant_owner") or not actor.organization_id:
        return _response(403, {"error": "merchant_owner_role_required"})
    args = {"TableName": table_name, "Limit": 100,
        "FilterExpression": "begins_with(record_key, :prefix) AND merchant_id = :merchant AND merchant_owner_actor_id = :owner",
        "ExpressionAttributeValues": {":prefix": {"S": "OFFER#"}, ":merchant": {"S": actor.organization_id},
                                      ":owner": {"S": actor.actor_id}}}
    params = event.get("queryStringParameters") or {}
    if params.get("cursor"):
        try:
            cursor = json.loads(params["cursor"])
            if set(cursor) != {"operation_id", "record_key"} or any(
                not isinstance(v, str) or not v or len(v) > 1024 for v in cursor.values()):
                raise ValueError()
            args["ExclusiveStartKey"] = {k: {"S": v} for k, v in cursor.items()}
        except (ValueError, TypeError):
            return _response(400, {"error": "invalid_sales_cursor"})
    try:
        page = dynamodb.scan(**args)
        rows = []
        for item in page.get("Items", []):
            if _s(item, "merchant_id") != actor.organization_id or _s(item, "merchant_owner_actor_id") != actor.actor_id:
                continue
            row = {field: _s(item, field) for field in ("operation_id", "offer_id", "description", "amount", "currency", "offer_status", "created_at", "expires_at")}
            state = dynamodb.get_item(TableName=table_name, Key={
                "operation_id": {"S": row["operation_id"]}, "record_key": {"S": "STATE"}}, ConsistentRead=True).get("Item") or {}
            if _s(state, "merchant_id") == actor.organization_id and _s(state, "merchant_owner_actor_id") == actor.actor_id and _s(state, "offer_id") == row["offer_id"]:
                row.update(payment_status=_s(state, "payment_status") or "NOT_REPORTED",
                           fulfillment_status=_s(state, "fulfillment_status") or "NOT_REPORTED")
            else:
                row.update(payment_status="NOT_LINKED", fulfillment_status="NOT_LINKED")
            rows.append(row)
        last = page.get("LastEvaluatedKey")
        next_cursor = json.dumps({k: v["S"] for k, v in last.items()}) if last else None
        return _response(200, {"offers": rows, "next_cursor": next_cursor,
            "coverage": "PAGED_OFFER_HISTORY", "notice": "Offers are not sales unless payment is verified."})
    except Exception:
        return _response(503, {"error": "merchant_history_not_available"})
