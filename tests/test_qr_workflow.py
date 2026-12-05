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
            merchant_owner=Actor("merchant-owner-1", "merchant_owner", now, "verified-merchant-contact"),
            merchant_account_authorized_at=now - timedelta(seconds=5),
            merchant_account_authorization_source="merchant-consent:account-binding-001",
            merchant_bank_account_id="pey-bank-account-id",
            merchant_declared_legal_name="Merchant Legal Name",
            concept="Order op-1",
            num_ref="1234567",
            now=now,
        )
