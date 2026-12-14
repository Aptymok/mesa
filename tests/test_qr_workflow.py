from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from mesa.contracts import Actor, Offer, PaymentAuthorization
from mesa.qr_workflow import QrCreationConflict, create_authorized_qr


class NoCallDynamo:
    def __getattr__(self, name):
        raise AssertionError("DynamoDB must not be called when authorization is invalid.")


class NoCallPey:
    def get_bank_account(self, _):
        raise AssertionError("Pey must not be called when authorization is invalid.")


def test_invalid_buyer_authorization_stops_before_external_side_effects():
    now = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)
    actor = Actor("supplier-1", "supplier", now, "verified-contact")
    offer = Offer("offer-1", "op-1", "merchant-1", Decimal("125.00"), "MXN",
                  "Food order", "merchant:offer-1", now - timedelta(minutes=1),
                  now + timedelta(minutes=5))
    authorization = PaymentAuthorization(
        "auth-1", "op-1", "offer-1", "buyer-1", "merchant-1",
        Decimal("125.00"), "MXN", "Order op-1",
        now - timedelta(seconds=10), now + timedelta(minutes=2),
    )
    with pytest.raises(ValueError):
        create_authorized_qr(
            dynamodb=NoCallDynamo(),
            table_name="mesa-operation-events",
            pey=NoCallPey(),
            actor=actor,
            offer=offer,
            authorization=authorization,
            merchant_owner=Actor("merchant-owner-1", "merchant_owner", now, "verified-merchant-contact", "merchant-1"),
            merchant_account_consent_id="account-consent-001",
            concept="Order op-1",
            num_ref="1234567",
            now=now,
        )


def test_automatic_qr_uses_persisted_merchant_identity_without_actor_object(monkeypatch):
    from types import SimpleNamespace
    from mesa import qr_workflow

    now = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)
    start = now - timedelta(minutes=2)
    expiry = now + timedelta(minutes=10)
    buyer = Actor("buyer-1", "buyer", start, "verified-contact")
    offer = Offer("offer-1", "op-1", "merchant-1", Decimal("125.00"), "MXN",
                  "Food order", "merchant:offer-1", start, expiry)
    auth = PaymentAuthorization("auth-1", "op-1", "offer-1", "buyer-1", "merchant-1",
                                Decimal("125.00"), "MXN", "Food order", start, expiry)
    monkeypatch.setattr(qr_workflow, "load_active_payment_authorization", lambda **_: {
        "buyer_id": "buyer-1", "offer_id": "offer-1", "merchant_id": "merchant-1",
        "amount": "125.00", "currency": "MXN", "purpose": "Food order",
        "authorized_at": start.isoformat(), "expires_at": expiry.isoformat(),
        "source_reference": "buyer-consent",
    })
    monkeypatch.setattr(qr_workflow, "load_active_merchant_payment_account_consent", lambda **_: {
        "owner_actor_id": "owner-1", "operation_id_scope": "op-1", "offer_id_scope": "offer-1",
        "authorized_amount": "125.00", "authorized_currency": "MXN",
        "expires_at": expiry.isoformat(), "bank_account_id": "bank-1",
        "declared_legal_name": "Merchant", "authorized_at": start.isoformat(),
        "owner_verified_at": start.isoformat(), "source_reference": "merchant-consent",
    })

    class Dynamo:
        exceptions = SimpleNamespace(TransactionCanceledException=type("Canceled", (Exception,), {}))

        def __init__(self):
            self.calls = []

        def transact_write_items(self, **kwargs):
            self.calls.append(kwargs["TransactItems"])

    class Pey:
        def get_bank_account(self, account_id):
            assert account_id == "bank-1"
            return SimpleNamespace(codi_status="ACTIVE", account_holder_name="Merchant")

        def create_qr(self, **kwargs):
            assert kwargs["bank_account_id"] == "bank-1"
            assert len(db.calls) == 1
            return SimpleNamespace(qr_id="test-qr", qr_string="test-string")

    db = Dynamo()
    qr = create_authorized_qr(dynamodb=db, table_name="table", pey=Pey(),
        actor=buyer, offer=offer, authorization=auth, merchant_owner_actor_id="owner-1",
        merchant_account_consent_id="consent-1", concept="Food order",
        num_ref="1234567", now=now)
    assert qr.qr_id == "test-qr"
    assert len(db.calls) == 2
    intent = next(item["Put"]["Item"] for item in db.calls[0]
                  if "Put" in item and item["Put"]["Item"]["record_key"]["S"] == "PAYMENT#INTENT")
    assert intent["merchant_owner_actor_id"]["S"] == "owner-1"
    assert intent["merchant_owner_verified_at"]["S"] == start.isoformat()
