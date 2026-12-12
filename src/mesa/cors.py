"""Shared browser-origin allowlist for MESA Lambda responses."""
from __future__ import annotations

import os
from typing import Any, Mapping

DEFAULT_WEB_ORIGINS = (
    "https://mesa-zeta-six.vercel.app",
    "https://mesa-jmarin-1113.vercel.app",
)


def configured_web_origins() -> tuple[str, ...]:
    configured = os.environ.get("MESA_WEB_ORIGINS", "")
    origins = tuple(
        value.strip().rstrip("/")
        for value in configured.split(",")
        if value.strip()
    )
    return origins or DEFAULT_WEB_ORIGINS


def default_cors_headers() -> dict[str, str]:
    return {
        "access-control-allow-origin": configured_web_origins()[0],
        "vary": "Origin",
    }


def apply_request_cors(response: Mapping[str, Any], event: Mapping[str, Any]) -> dict[str, Any]:
    headers = dict(response.get("headers") or {})
    headers.pop("access-control-allow-origin", None)
    headers["vary"] = "Origin"

    request_headers = event.get("headers") or {}
    origin = next(
        (
            value
            for key, value in request_headers.items()
            if isinstance(key, str) and key.lower() == "origin"
        ),
        None,
    )
    if isinstance(origin, str) and origin.rstrip("/") in configured_web_origins():
        headers["access-control-allow-origin"] = origin.rstrip("/")

    return {**response, "headers": headers}
