from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from mesa.authorization import AuthorizationDenied, authorize_charge
from mesa.contracts import Actor, Offer, PaymentAuthorization


def fixture_records():
    now = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)
    actor = Actor("buyer-1", "buyer", now, "verified-contact-1")
    offer = Offer("offer-1", "op-1", "merchant-1", Decimal("125.00"), "MXN",
                  "Quesadillas", "merchant-catalog:offer-1", now - timedelta(minutes=1),
                  now + timedelta(minutes=10))
    auth = PaymentAuthorization("auth-1", "op-1", "offer-1", "buyer-1", "merchant-1",
                                Decimal("125.00"), "MXN", "Order op-1",
                                now - timedelta(seconds=30), now + timedelta(minutes=5))
    return now, actor, offer, auth


def test_valid_authorization_allows_charge():
    now, actor, offer, auth = fixture_records()
    authorize_charge(actor=actor, offer=offer, authorization=auth, now=now)


def test_different_amount_is_denied():
    now, actor, offer, auth = fixture_records()
    altered = replace(auth, amount=Decimal("126.00"))
    with pytest.raises(AuthorizationDenied):
        authorize_charge(actor=actor, offer=offer, authorization=altered, now=now)


def test_non_buyer_cannot_authorize():
    now, actor, offer, auth = fixture_records()
    supplier = replace(actor, role="supplier")
    with pytest.raises(AuthorizationDenied):
        authorize_charge(actor=supplier, offer=offer, authorization=auth, now=now)
