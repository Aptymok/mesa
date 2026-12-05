"""Minimal API Gateway Lambda entry point; readiness is intentionally not implied."""
from __future__ import annotations

import json
from typing import Any, Mapping


def handler(event: Mapping[str, Any], context: Any) -> dict[str, Any]:
    method = event.get("httpMethod")
    path = event.get("path")

    if method == "GET" and path == "/health":
        return {
            "statusCode": 200,
            "headers": {"content-type": "application/json", "cache-control": "no-store"},
            "body": json.dumps({
                "service": "mesa-api",
                "status": "alive",
                "readiness": "incomplete",
                "production_payments_enabled": False,
            }),
        }

    return {
        "statusCode": 404,
        "headers": {"content-type": "application/json", "cache-control": "no-store"},
        "body": json.dumps({"error": "not_found"}),
    }
