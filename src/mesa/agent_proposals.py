"""Evidence-backed, non-executing form proposals for human review."""
from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Mapping


def build_agent_proposal(
    *, operation_id: str, state: Mapping[str, Any], events: list[Mapping[str, Any]],
    buyer_authorizations: list[Mapping[str, Any]],
    buyer_authorization_revocations: list[Mapping[str, Any]],
    merchant_consent: Mapping[str, Any] | None,
    merchant_consent_revocation: Mapping[str, Any] | None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Prepare prefill values only from persisted observations and current authority."""
    instant = now or datetime.now(timezone.utc)
    if instant.tzinfo is None:
        raise ValueError("Proposal timestamp must be timezone-aware.")
    merchant_id = state.get("merchant_id")
    quantity_text = state.get("request_quantity")
    currency = str(state.get("request_currency") or "").upper()
    observation = None
    for event in reversed(events):
        if event.get("event_type") != "CATALOG_OBSERVATIONS":
            continue
        items = (event.get("payload") or {}).get("items", [])
        if not isinstance(items, list):
            continue
        observation = next((item for item in items if isinstance(item, Mapping)
                            and item.get("merchant_id") == merchant_id
                            and item.get("source_reference")
                            and item.get("price_amount") is not None), None)
        if observation:
            break
    offer = None
    if observation and merchant_id and quantity_text and currency:
        try:
            quantity = int(quantity_text)
            unit_price = Decimal(str(observation["price_amount"]))
            observed_currency = str(observation.get("currency") or "").upper()
            total = unit_price * quantity
            if quantity > 0 and unit_price.is_finite() and unit_price > 0 and observed_currency == currency:
                source_reference = str(observation["source_reference"])
                identity = hashlib.sha256(f"{operation_id}:{source_reference}".encode()).hexdigest()[:24]
                expires = instant.astimezone(timezone.utc) + timedelta(minutes=30)
                offer = {
                    "operation_id": operation_id,
                    "source_reference": source_reference,
                    "description": str(observation.get("title") or observation.get("name") or state.get("request_item_query") or "Observed catalog item"),
                    "quantity": quantity,
                    "amount": format(total, ".2f"),
                    "currency": currency,
                    "expires_at": expires.isoformat(),
                    "idempotency_reference": f"mesa-{identity}",
                    "epistemic_status": "DERIVED_FROM_OBSERVED_CATALOG",
                }
        except (ValueError, TypeError, InvalidOperation):
            offer = None
    revoked_ids = {item.get("authorization_id") for item in buyer_authorization_revocations}
    active_authorization = None
    for candidate_authorization in reversed(buyer_authorizations):
        if not candidate_authorization.get("authorization_id") or candidate_authorization.get("authorization_id") in revoked_ids:
            continue
        expiry_text = candidate_authorization.get("expires_at")
        if expiry_text:
            try:
                if datetime.fromisoformat(str(expiry_text)) <= instant:
                    continue
            except ValueError:
                continue
        active_authorization = candidate_authorization
        break
    consent_active = bool(
        merchant_consent and merchant_consent.get("consent_id")
        and not merchant_consent_revocation
    )
    payment_reference = str(int(hashlib.sha256(operation_id.encode("utf-8")).hexdigest()[:12], 16) % 9999999 + 1).zfill(7)
    payment = {
        "operation_id": operation_id,
        "buyer_authorization_id": active_authorization.get("authorization_id") if active_authorization else None,
        "merchant_account_consent_id": merchant_consent.get("consent_id") if consent_active else None,
        "payment_concept": ((offer or {}).get("description") or state.get("request_item_query") or "")[:40],
        "payment_reference": payment_reference if active_authorization and consent_active else None,
        "merchant_id": merchant_consent.get("merchant_id") if consent_active else merchant_id,
        "bank_account_id": merchant_consent.get("bank_account_id") if consent_active else None,
        "merchant_legal_name": merchant_consent.get("declared_legal_name") if consent_active else None,
    }
    return {
        "offer": offer,
        "payment": payment,
        "field_provenance": {
            "offer.source_reference": "OBSERVED_CATALOG_EVENT",
            "offer.description": "OBSERVED_CATALOG_EVENT_OR_BUYER_REQUEST",
            "offer.quantity": "BUYER_DECLARED_REQUEST",
            "offer.amount": "DERIVED_FROM_OBSERVED_UNIT_PRICE_TIMES_DECLARED_QUANTITY",
            "offer.currency": "BUYER_DECLARED_AND_CATALOG_MATCHED",
            "offer.expires_at": "PROPOSED_30_MINUTE_REVIEW_WINDOW",
            "offer.idempotency_reference": "DETERMINISTIC_DERIVATION",
            "payment.buyer_authorization_id": "ACTIVE_PERSISTED_BUYER_AUTHORIZATION" if active_authorization else "NOT_OBSERVED",
            "payment.merchant_account_consent_id": "ACTIVE_PERSISTED_MERCHANT_CONSENT" if consent_active else "NOT_OBSERVED_OR_REVOKED",
        },
        "human_confirmation_required": True,
        "execution_performed": False,
    }
