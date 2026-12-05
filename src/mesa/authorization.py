"""Deterministic authorization checks. LLM output is never an authorization."""
from datetime import datetime, timezone
from decimal import Decimal

from mesa.contracts import Actor, Offer, PaymentAuthorization


class AuthorizationDenied(ValueError):
    """Raised when a charge is not covered by a valid human authorization."""


def authorize_charge(
    *,
    actor: Actor,
    offer: Offer,
    authorization: PaymentAuthorization,
    now: datetime | None = None,
) -> None:
    """Validate exact buyer, operation, merchant, offer and amount binding."""
    instant = now or datetime.now(timezone.utc)

    if actor.role != "buyer" or actor.actor_id != authorization.buyer_id:
        raise AuthorizationDenied("The authenticated actor is not the authorizing buyer.")
    if authorization.revoked_at is not None:
        raise AuthorizationDenied("The authorization has been revoked.")
    if not (authorization.authorized_at <= instant < authorization.expires_at):
        raise AuthorizationDenied("The authorization is not currently valid.")
    if not (offer.observed_at <= instant < offer.expires_at):
        raise AuthorizationDenied("The offer is stale or expired.")
    if authorization.operation_id != offer.operation_id:
        raise AuthorizationDenied("Authorization and offer refer to different operations.")
    if authorization.offer_id != offer.offer_id:
        raise AuthorizationDenied("Authorization does not identify this offer.")
    if authorization.merchant_id != offer.merchant_id:
        raise AuthorizationDenied("Authorization does not identify this merchant.")
    if authorization.amount != offer.amount or authorization.amount <= Decimal("0"):
        raise AuthorizationDenied("Authorized amount does not match the offer.")
    if authorization.currency.upper() != offer.currency.upper():
        raise AuthorizationDenied("Authorized currency does not match the offer.")
    if not authorization.purpose.strip():
        raise AuthorizationDenied("A payment purpose is required.")
