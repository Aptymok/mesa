"""Resolve authenticated API Gateway Cognito claims into a bounded MESA actor."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Mapping

from mesa.contracts import Actor


class AuthenticationError(PermissionError):
    """Request is not backed by a verified MESA participant identity."""


def actor_from_apigateway_event(event: Mapping[str, Any]) -> Actor:
    request_context = event.get("requestContext")
    authorizer = request_context.get("authorizer") if isinstance(request_context, dict) else None
    claims = authorizer.get("claims") if isinstance(authorizer, dict) else None
    if not isinstance(claims, dict):
        raise AuthenticationError("Cognito-authenticated claims are required.")

    actor_id = claims.get("sub")
    email = claims.get("email")
    email_verified = str(claims.get("email_verified", "")).lower() == "true"
    auth_time = claims.get("auth_time")
    groups_value = claims.get("cognito:groups", [])

    if not isinstance(actor_id, str) or not actor_id:
        raise AuthenticationError("Authenticated actor subject is missing.")
    if not isinstance(email, str) or not email or not email_verified:
        raise AuthenticationError("A verified email contact is required.")
    try:
        authenticated_epoch = int(auth_time)
        authenticated_at = datetime.fromtimestamp(authenticated_epoch, tz=timezone.utc)
    except (TypeError, ValueError, OverflowError) as exc:
        raise AuthenticationError("Cognito authentication time is missing or invalid.") from exc

    if isinstance(groups_value, str):
        groups = {value.strip() for value in groups_value.split(",") if value.strip()}
    elif isinstance(groups_value, list):
        groups = {value for value in groups_value if isinstance(value, str)}
    else:
        groups = set()

    if not groups:
        groups = {"buyers"}
    if groups - {"buyers", "merchant_owners"}:
        raise AuthenticationError("Actor belongs to an unrecognized MESA role group.")
    is_merchant_owner = "merchant_owners" in groups
    if is_merchant_owner:
        organization_id = claims.get("custom:merchant_id")
        if not isinstance(organization_id, str) or not organization_id:
            raise AuthenticationError("Merchant-owner identity is missing its admin-assigned merchant binding.")
    else:
        organization_id = None
    # The token can carry both roles. Individual endpoints enforce the role
    # required for each action through Actor.has_role().
    role = "merchant_owner" if is_merchant_owner and "buyers" not in groups else "buyer"

    return Actor(
        actor_id=actor_id,
        role=role,
        verified_at=authenticated_at,
        contact_reference=email,
        organization_id=organization_id,
        identity_provider="cognito",
        roles=frozenset({"buyer" if group == "buyers" else "merchant_owner" for group in groups}),
    )
