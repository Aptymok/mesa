"""Immutable buyer payment authorization and append-only revocation evidence."""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

from mesa.contracts import Actor, PaymentAuthorization


class BuyerAuthorizationError(ValueError):
    """Buyer authorization is missing, invalid, or revoked."""


def persist_payment_authorization(
    *,
    client: Any,
    table_name: str,
    buyer: Actor,
    authorization: PaymentAuthorization,
    source_reference: str,
    now: datetime | None = None,
) -> None:
    """Persist the buyer's explicit authorization as an immutable operation record."""
    instant = now or datetime.now(timezone.utc)
    if not buyer.has_role("buyer") or buyer.actor_id != authorization.buyer_id:
        raise BuyerAuthorizationError("Only the authenticated buyer may authorize this payment.")
    if authorization.authorized_at.utcoffset() is None or authorization.expires_at.utcoffset() is None:
        raise BuyerAuthorizationError("Authorization timestamps must include a timezone.")
    if buyer.verified_at.utcoffset() is None or buyer.verified_at > authorization.authorized_at or not buyer.contact_reference.strip():
        raise BuyerAuthorizationError("Buyer identity must be verified before the payment authorization is issued.")
    if not (authorization.authorized_at <= instant < authorization.expires_at):
        raise BuyerAuthorizationError("Buyer authorization is not currently valid.")
    if authorization.revoked_at is not None:
        raise BuyerAuthorizationError("Buyer authorization has already been revoked.")
    if not authorization.amount.is_finite() or authorization.amount <= Decimal("0"):
        raise BuyerAuthorizationError("Authorized amount must be a finite positive value.")
    if not all(value.strip() for value in (authorization.operation_id, authorization.authorization_id, authorization.offer_id, authorization.merchant_id)):
        raise BuyerAuthorizationError("Buyer authorization is missing an operation, authorization, offer, or merchant identity.")
    if not source_reference.strip() or not authorization.purpose.strip():
        raise BuyerAuthorizationError("Buyer authorization needs a purpose and traceable source.")

    client.put_item(
        TableName=table_name,
        Item={
            "operation_id": {"S": authorization.operation_id},
            "record_key": {"S": f"AUTH#{authorization.authorization_id}"},
            "authorization_id": {"S": authorization.authorization_id},
            "buyer_id": {"S": buyer.actor_id},
            "offer_id": {"S": authorization.offer_id},
            "merchant_id": {"S": authorization.merchant_id},
            "amount": {"S": format(authorization.amount, "f")},
            "currency": {"S": authorization.currency.upper()},
            "purpose": {"S": authorization.purpose},
            "authorized_at": {"S": authorization.authorized_at.astimezone(timezone.utc).isoformat()},
            "expires_at": {"S": authorization.expires_at.astimezone(timezone.utc).isoformat()},
            "source_reference": {"S": source_reference},
            "buyer_verified_at": {"S": buyer.verified_at.astimezone(timezone.utc).isoformat()},
            "buyer_contact_reference": {"S": buyer.contact_reference},
            "buyer_identity_provider": {"S": buyer.identity_provider or ""},
            "epistemic_status": {"S": "DECLARED"},
        },
        ConditionExpression="attribute_not_exists(operation_id) AND attribute_not_exists(record_key)",
    )


def revoke_payment_authorization(
    *,
    client: Any,
    table_name: str,
    operation_id: str,
    buyer: Actor,
    authorization_id: str,
    revocation_id: str,
    source_reference: str,
    revoked_at: datetime,
) -> None:
    """Append a revocation record; never mutate the original authorization."""
    if revoked_at.utcoffset() is None or revoked_at > datetime.now(timezone.utc):
        raise BuyerAuthorizationError("Revocation timestamp must be timezone-aware and not in the future.")
    if not buyer.has_role("buyer"):
        raise BuyerAuthorizationError("Only the buyer may revoke this payment authorization.")
    if buyer.verified_at.utcoffset() is None or buyer.verified_at > revoked_at or not buyer.contact_reference.strip():
        raise BuyerAuthorizationError("Buyer identity verification is missing or not yet valid.")
    if not all(value.strip() for value in (operation_id, authorization_id, revocation_id, source_reference)):
        raise BuyerAuthorizationError("Revocation is missing required identity or provenance.")

    auth_key = {
        "operation_id": {"S": operation_id},
        "record_key": {"S": f"AUTH#{authorization_id}"},
    }
    existing = client.get_item(TableName=table_name, Key=auth_key, ConsistentRead=True).get("Item")
    if not existing or existing.get("buyer_id", {}).get("S") != buyer.actor_id:
        raise BuyerAuthorizationError("Buyer authorization was not found for this actor.")

    client.put_item(
        TableName=table_name,
        Item={
            "operation_id": {"S": operation_id},
            "record_key": {"S": f"AUTH_REVOCATION#{authorization_id}"},
            "authorization_id": {"S": authorization_id},
            "buyer_id": {"S": buyer.actor_id},
            "revocation_id": {"S": revocation_id},
            "revoked_at": {"S": revoked_at.astimezone(timezone.utc).isoformat()},
            "source_reference": {"S": source_reference},
            "epistemic_status": {"S": "DECLARED"},
        },
        ConditionExpression="attribute_not_exists(operation_id) AND attribute_not_exists(record_key)",
    )


def load_active_payment_authorization(
    *,
    client: Any,
    table_name: str,
    operation_id: str,
    authorization_id: str,
) -> dict[str, str]:
    key = {
        "operation_id": {"S": operation_id},
        "record_key": {"S": f"AUTH#{authorization_id}"},
    }
    record = client.get_item(TableName=table_name, Key=key, ConsistentRead=True).get("Item")
    if not record:
        raise BuyerAuthorizationError("Persisted buyer authorization does not exist.")
    revoked = client.get_item(
        TableName=table_name,
        Key={
            "operation_id": {"S": operation_id},
            "record_key": {"S": f"AUTH_REVOCATION#{authorization_id}"},
        },
        ConsistentRead=True,
    ).get("Item")
    if revoked:
        raise BuyerAuthorizationError("Buyer authorization has been revoked.")

    fields = (
        "authorization_id", "buyer_id", "offer_id", "merchant_id",
        "amount", "currency", "purpose", "authorized_at", "expires_at",
        "source_reference", "buyer_verified_at", "buyer_contact_reference",
        "buyer_identity_provider",
    )
    result = {field: record.get(field, {}).get("S", "") for field in fields}
    if any(not value for value in result.values()):
        raise BuyerAuthorizationError("Persisted buyer authorization is incomplete.")
    return result
