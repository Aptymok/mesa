"""Immutable merchant payment-account consent and revocation evidence."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from mesa.contracts import Actor


class MerchantAccountAuthorizationError(ValueError):
    """Merchant account consent is missing, invalid, or revoked."""


def authorize_merchant_payment_account(
    *,
    client: Any,
    table_name: str,
    merchant_id: str,
    merchant_owner: Actor,
    consent_id: str,
    bank_account_id: str,
    declared_legal_name: str,
    source_reference: str,
    authorized_at: datetime,
    now: datetime | None = None,
    operation_id_scope: str = "",
    offer_id_scope: str = "",
    authorized_amount: str = "",
    authorized_currency: str = "",
    expires_at: datetime | None = None,
) -> None:
    """Persist immutable, offer-scoped merchant consent for one fixed payment."""
    instant = now or datetime.now(timezone.utc)
    if not merchant_owner.has_role("merchant_owner") or merchant_owner.organization_id != merchant_id:
        raise MerchantAccountAuthorizationError("Actor is not an authenticated owner of this merchant.")
    if authorized_at.utcoffset() is None or authorized_at > instant or expires_at is None or expires_at.utcoffset() is None or not instant < expires_at:
        raise MerchantAccountAuthorizationError("Merchant consent timestamp is invalid.")
    if merchant_owner.verified_at.utcoffset() is None or merchant_owner.verified_at > authorized_at:
        raise MerchantAccountAuthorizationError("Merchant-owner identity must be verified before account consent is issued.")
    if not merchant_owner.contact_reference.strip():
        raise MerchantAccountAuthorizationError("Merchant-owner verified contact is missing.")
    if not all(value.strip() for value in (merchant_id, consent_id, bank_account_id, declared_legal_name, source_reference, operation_id_scope, offer_id_scope, authorized_amount, authorized_currency)): 
        raise MerchantAccountAuthorizationError("Merchant consent is missing required identity or provenance.")

    client.put_item(
        TableName=table_name,
        Item={
            "operation_id": {"S": f"MERCHANT#{merchant_id}"},
            "record_key": {"S": f"ACCOUNT_AUTH#{consent_id}"},
            "consent_id": {"S": consent_id},
            "merchant_id": {"S": merchant_id},
            "owner_actor_id": {"S": merchant_owner.actor_id},
            "owner_verified_at": {"S": merchant_owner.verified_at.astimezone(timezone.utc).isoformat()},
            "bank_account_id": {"S": bank_account_id},
            "declared_legal_name": {"S": declared_legal_name},
            "authorized_at": {"S": authorized_at.astimezone(timezone.utc).isoformat()},
            "source_reference": {"S": source_reference},
            "operation_id_scope": {"S": operation_id_scope},
            "offer_id_scope": {"S": offer_id_scope},
            "authorized_amount": {"S": authorized_amount},
            "authorized_currency": {"S": authorized_currency.upper()},
            "expires_at": {"S": expires_at.astimezone(timezone.utc).isoformat()},
            "epistemic_status": {"S": "DECLARED"},
        },
        ConditionExpression="attribute_not_exists(operation_id) AND attribute_not_exists(record_key)",
    )


def revoke_merchant_payment_account(
    *,
    client: Any,
    table_name: str,
    merchant_id: str,
    merchant_owner: Actor,
    consent_id: str,
    revocation_id: str,
    source_reference: str,
    revoked_at: datetime,
) -> None:
    """Append a separate revocation record; preserve the original consent unchanged."""
    if revoked_at.utcoffset() is None or revoked_at > datetime.now(timezone.utc):
        raise MerchantAccountAuthorizationError("Revocation timestamp must be timezone-aware and not in the future.")
    if not merchant_owner.has_role("merchant_owner") or merchant_owner.organization_id != merchant_id:
        raise MerchantAccountAuthorizationError("Actor is not an authenticated owner of this merchant.")
    if merchant_owner.verified_at.utcoffset() is None or merchant_owner.verified_at > revoked_at or not merchant_owner.contact_reference.strip():
        raise MerchantAccountAuthorizationError("Merchant-owner identity verification is missing or not yet valid.")
    if not all(value.strip() for value in (merchant_id, consent_id, revocation_id, source_reference)):
        raise MerchantAccountAuthorizationError("Merchant revocation is missing required identity or provenance.")

    partition = f"MERCHANT#{merchant_id}"
    consent_key = {
        "operation_id": {"S": partition},
        "record_key": {"S": f"ACCOUNT_AUTH#{consent_id}"},
    }
    consent = client.get_item(TableName=table_name, Key=consent_key, ConsistentRead=True).get("Item")
    if not consent or consent.get("owner_actor_id", {}).get("S") != merchant_owner.actor_id:
        raise MerchantAccountAuthorizationError("Merchant account consent was not found for this owner.")

    client.put_item(
        TableName=table_name,
        Item={
            "operation_id": {"S": partition},
            "record_key": {"S": f"ACCOUNT_AUTH_REVOCATION#{consent_id}"},
            "consent_id": {"S": consent_id},
            "merchant_id": {"S": merchant_id},
            "owner_actor_id": {"S": merchant_owner.actor_id},
            "revocation_id": {"S": revocation_id},
            "revoked_at": {"S": revoked_at.astimezone(timezone.utc).isoformat()},
            "source_reference": {"S": source_reference},
            "epistemic_status": {"S": "DECLARED"},
        },
        ConditionExpression="attribute_not_exists(operation_id) AND attribute_not_exists(record_key)",
    )


def load_active_merchant_payment_account_consent(
    *,
    client: Any,
    table_name: str,
    merchant_id: str,
    consent_id: str,
) -> dict[str, str]:
    partition = f"MERCHANT#{merchant_id}"
    consent_key = {
        "operation_id": {"S": partition},
        "record_key": {"S": f"ACCOUNT_AUTH#{consent_id}"},
    }
    consent = client.get_item(TableName=table_name, Key=consent_key, ConsistentRead=True).get("Item")
    if not consent:
        raise MerchantAccountAuthorizationError("Merchant account consent does not exist.")
    revoked = client.get_item(
        TableName=table_name,
        Key={
            "operation_id": {"S": partition},
            "record_key": {"S": f"ACCOUNT_AUTH_REVOCATION#{consent_id}"},
        },
        ConsistentRead=True,
    ).get("Item")
    if revoked:
        raise MerchantAccountAuthorizationError("Merchant account consent has been revoked.")

    def value(key: str) -> str:
        return consent.get(key, {}).get("S", "")

    required = ("owner_actor_id", "owner_verified_at", "bank_account_id", "declared_legal_name", "authorized_at", "source_reference", "operation_id_scope", "offer_id_scope", "authorized_amount", "authorized_currency", "expires_at")
    result = {key: value(key) for key in required}
    if any(not result[key] for key in required):
        raise MerchantAccountAuthorizationError("Merchant account consent record is incomplete.")
    return result
