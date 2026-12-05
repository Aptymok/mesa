"""Deterministic contract checks for normalized provider observations."""
from datetime import datetime, timezone
from decimal import Decimal

import pytest

from mesa.contracts import EpistemicStatus
from mesa.payments import NormalizedPayment, PaymentMismatch, _validate_provider_observation


def payment(**changes):
    values = dict(
        transaction_id="provider-tx-001",
        operation_id="operation-001",
        merchant_id="merchant-001",
        qr_id="qr-001",
        bank_account_id="bank-account-001",
        amount=Decimal("125.00"),
        currency="MXN",
        status="PAID",
        payment_method="CODI",
        observed_at=datetime(2026, 12, 5, 18, 0, tzinfo=timezone.utc),
        source_event_id="provider-event-001",
        epistemic_status=EpistemicStatus.OBSERVED,
    )
    values.update(changes)
    return NormalizedPayment(**values)


def test_accepts_only_observed_paid_codi_transaction():
    _validate_provider_observation(payment())


@pytest.mark.parametrize("changes", [
    {"status": "PENDING"},
    {"payment_method": "CARD"},
    {"amount": Decimal("0")},
    {"epistemic_status": EpistemicStatus.INFERRED},
    {"observed_at": datetime(2026, 12, 5, 18, 0)},
])
def test_rejects_unqualified_payment_observation(changes):
    with pytest.raises(PaymentMismatch):
        _validate_provider_observation(payment(**changes))
