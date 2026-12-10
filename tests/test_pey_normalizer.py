from decimal import Decimal

import pytest

from mesa.pey_client import PeyTransaction
from mesa.pey_normalizer import PeyPayloadError, normalize_qr_payment


def webhook(**changes):
    value = {
        "type": "codi.qr.payment_received",
        "amount": 125,
        "codiQrId": "qr-banxico-001",
        "bankAccountId": "pey-bank-001",
        "transactionId": "pey-tx-001",
        "datePaid": 1796493600,
    }
    value.update(changes)
    return value


def transaction(**changes):
    value = dict(
        transaction_id="pey-tx-001",
        status="PAID",
        amount=Decimal("125"),
        currency="MXN",
        payment_method="CODI",
        payable_type="API_CODI_QR",
        payable_id="qr-banxico-001",
        date_paid=1796493600,
        raw={},
    )
    value.update(changes)
    return PeyTransaction(**value)


def test_normalizes_only_matching_qr_transaction_readback():
    result = normalize_qr_payment(
        webhook(), transaction(), operation_id="op-1", merchant_id="merchant-1", expected_bank_account_id="pey-bank-001"
    )
    assert result.transaction_id == "pey-tx-001"
    assert result.qr_id == "qr-banxico-001"
    assert result.amount == Decimal("125")
    assert result.payment_method == "CODI"


@pytest.mark.parametrize("changes", [
    {"type": "codi.pn.payment_received"},
    {"transactionId": "different-tx"},
    {"codiQrId": "different-qr"},
    {"bankAccountId": "different-bank"},
    {"amount": 126},
])
def test_rejects_webhook_that_disagrees_with_readback(changes):
    with pytest.raises(PeyPayloadError):
        normalize_qr_payment(
            webhook(**changes), transaction(), operation_id="op-1", merchant_id="merchant-1", expected_bank_account_id="pey-bank-001"
        )


@pytest.mark.parametrize("changes", [
    {"status": "PENDING"},
    {"payment_method": "CARD"},
    {"payable_type": "PAYMENT_LINK"},
    {"payable_id": "different-qr"},
    {"amount": Decimal("126")},
    {"currency": "USD"},
])
def test_rejects_nonmatching_transaction_readback(changes):
    with pytest.raises(PeyPayloadError):
        normalize_qr_payment(
            webhook(), transaction(**changes), operation_id="op-1", merchant_id="merchant-1", expected_bank_account_id="pey-bank-001"
        )



def test_normalizes_when_optional_bank_account_id_is_omitted():
    payload = webhook()
    payload.pop("bankAccountId")
    result = normalize_qr_payment(
        payload, transaction(), operation_id="op-1", merchant_id="merchant-1",
        expected_bank_account_id="pey-bank-001",
    )
    assert result.bank_account_id == "pey-bank-001"
