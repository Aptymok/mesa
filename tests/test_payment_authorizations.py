from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from mesa.contracts import Actor, PaymentAuthorization
from mesa.payment_authorizations import BuyerAuthorizationError, persist_payment_authorization


class NoCall:
    def __getattr__(self, name):
        raise AssertionError("Invalid buyer authority must be rejected before persistence.")


def test_only_the_authorized_verified_buyer_can_persist_payment_consent():
    now = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)
    buyer = Actor("supplier-1", "supplier", now, "verified-contact")
    authorization = PaymentAuthorization(
        "auth-1", "op-1", "offer-1", "buyer-1", "merchant-1",
        Decimal("125.00"), "MXN", "Order op-1",
        now - timedelta(seconds=10), now + timedelta(minutes=2),
    )
    with pytest.raises(BuyerAuthorizationError):
        persist_payment_authorization(
            client=NoCall(),
            table_name="mesa-operation-events",
            buyer=buyer,
            authorization=authorization,
            source_reference="buyer-consent:1",
            now=now,
        )
