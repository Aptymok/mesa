"""Normalize a Pey QR payment webhook only after authenticated read-back."""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Mapping

from mesa.contracts import EpistemicStatus
from mesa.payments import NormalizedPayment
from mesa.pey_client import PeyTransaction


class PeyPayloadError(ValueError):
    """Webhook and provider read-back do not describe the same CoDi QR payment."""


def normalize_qr_payment(
    webhook: Mapping[str, Any],
    transaction: PeyTransaction,
    *,
    operation_id: str,
    merchant_id: str,
    expected_bank_account_id: str,
) -> NormalizedPayment:
    """Require the QR webhook and GET /transaction/:id to agree before persistence."""
    if webhook.get("type") != "codi.qr.payment_received":
        raise PeyPayloadError("Unexpected Pey webhook type.")
    transaction_id = webhook.get("transactionId")
    qr_id = webhook.get("codiQrId")
    if not isinstance(transaction_id, str) or not transaction_id:
        raise PeyPayloadError("Webhook transactionId is missing.")
    if not isinstance(qr_id, str) or not qr_id:
        raise PeyPayloadError("Webhook codiQrId is missing.")
    # Pey includes bankAccountId only when it was supplied at QR creation.
    # MESA always validates against the destination persisted on the operation;
    # when Pey omits the optional webhook field, that persisted value remains canonical.
    bank_account_id = webhook.get("bankAccountId")
    if bank_account_id is not None and (
        not isinstance(bank_account_id, str) or not bank_account_id
    ):
        raise PeyPayloadError("Webhook bankAccountId is invalid.")
    if bank_account_id is not None and bank_account_id != expected_bank_account_id:
        raise PeyPayloadError("Webhook bankAccountId does not match the merchant authorized destination.")
    bank_account_id = expected_bank_account_id
    if not isinstance(bank_account_id, str) or not bank_account_id:
        raise PeyPayloadError("Persisted merchant bank-account identity is missing.")
    if transaction.transaction_id != transaction_id:
        raise PeyPayloadError("Webhook and Pey transaction read-back IDs differ.")
    if transaction.status != "PAID":
        raise PeyPayloadError("Pey transaction read-back is not PAID.")
    if transaction.payment_method != "CODI":
        raise PeyPayloadError("Pey transaction read-back is not CoDi.")
    if transaction.payable_type != "API_CODI_QR":
        raise PeyPayloadError("Pey transaction does not belong to a CoDi QR.")
    if transaction.payable_id != qr_id:
        raise PeyPayloadError("Pey transaction belongs to a different QR.")

    try:
        webhook_amount = Decimal(str(webhook["amount"]))
        webhook_date_paid = int(webhook["datePaid"])
    except (KeyError, TypeError, ValueError, InvalidOperation) as exc:
        raise PeyPayloadError("Webhook amount or datePaid is missing or invalid.") from exc
    if webhook_amount != transaction.amount:
        raise PeyPayloadError("Webhook and transaction read-back amounts differ.")
    if transaction.currency.upper() != "MXN":
        raise PeyPayloadError("CoDi payment currency is not MXN.")
    if transaction.date_paid is not None and transaction.date_paid != webhook_date_paid:
        raise PeyPayloadError("Webhook and transaction read-back payment timestamps differ.")

    return NormalizedPayment(
        transaction_id=transaction_id,
        operation_id=operation_id,
        merchant_id=merchant_id,
        qr_id=qr_id,
        bank_account_id=bank_account_id,
        amount=transaction.amount,
        currency=transaction.currency.upper(),
        status=transaction.status,
        payment_method=transaction.payment_method,
        observed_at=datetime.fromtimestamp(webhook_date_paid, tz=timezone.utc),
        source_event_id=transaction_id,
        epistemic_status=EpistemicStatus.OBSERVED,
    )
