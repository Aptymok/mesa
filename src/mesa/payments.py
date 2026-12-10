"""Idempotent recording of normalized, verified CoDi payment observations.

This module is deliberately downstream of signature verification and Pey-specific
payload normalization. It never creates a QR, initiates a charge, or releases fulfillment.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

from mesa.contracts import EpistemicStatus


class PaymentMismatch(ValueError):
    """A verified provider event does not match the authorized operation."""


class PaymentPersistenceConflict(RuntimeError):
    """A payment could not be durably classified; caller must not ACK it."""


@dataclass(frozen=True, slots=True)
class NormalizedPayment:
    transaction_id: str
    operation_id: str
    merchant_id: str
    qr_id: str
    bank_account_id: str
    amount: Decimal
    currency: str
    status: str
    payment_method: str
    observed_at: datetime
    source_event_id: str
    epistemic_status: EpistemicStatus = EpistemicStatus.OBSERVED


@dataclass(frozen=True, slots=True)
class PaymentRecordResult:
    classification: str
    transaction_id: str
    fulfillment_release_ready: bool


def _s(item: dict[str, Any], key: str) -> str:
    value = item.get(key, {}).get("S")
    return value if isinstance(value, str) else ""



def _duplicate_result(existing: dict[str, Any], transaction_id: str) -> PaymentRecordResult:
    classification = _s(existing, "classification")
    if classification == "ACCEPTED":
        return PaymentRecordResult("DUPLICATE_ACCEPTED", transaction_id, False)
    if classification == "OVERPAYMENT":
        return PaymentRecordResult("DUPLICATE_OVERPAYMENT", transaction_id, False)
    raise PaymentPersistenceConflict("Existing transaction record has no recognized classification.")


def _validate_provider_observation(payment: NormalizedPayment) -> None:
    required = (
        payment.transaction_id,
        payment.operation_id,
        payment.merchant_id,
        payment.bank_account_id,
        payment.currency,
        payment.source_event_id,
    )
    if any(not value.strip() for value in required) or not (payment.qr_id.strip() or payment.bank_account_id.strip()):
        raise PaymentMismatch("Payment observation is missing a required identity field.")
    if not payment.amount.is_finite() or payment.amount <= Decimal("0"):
        raise PaymentMismatch("Payment amount must be positive.")
    if payment.status != "PAID":
        raise PaymentMismatch("Only a provider-normalized PAID transaction can be recorded here.")
    if payment.payment_method != "CODI":
        raise PaymentMismatch("The observed payment method is not CoDi.")
    if payment.epistemic_status != EpistemicStatus.OBSERVED:
        raise PaymentMismatch("A payment event must be an observed provider fact.")
    if payment.observed_at.tzinfo is None:
        raise PaymentMismatch("Payment observation timestamp must include a timezone.")


def record_verified_payment(
    *,
    client: Any,
    table_name: str,
    payment: NormalizedPayment,
) -> PaymentRecordResult:
    """Persist a payment once and make fulfillment eligible at most once.

    The operation must already have a STATE item with:
      payment_status=PENDING, fulfillment_status=HELD,
      expected_merchant_id, expected_qr_id, expected_amount, expected_currency.

    The first matching transaction atomically becomes the accepted payment and
    moves fulfillment to RELEASE_READY. A later, distinct transaction is durably
    classified as OVERPAYMENT without changing fulfillment. A repeated transaction
    ID is acknowledged as a duplicate only after a consistent read confirms that
    the original record is durable.
    """
    _validate_provider_observation(payment)

    key = {
        "operation_id": {"S": payment.operation_id},
        "record_key": {"S": f"PAYMENT#TX#{payment.transaction_id}"},
    }
    state_key = {
        "operation_id": {"S": payment.operation_id},
        "record_key": {"S": "STATE"},
    }
    existing = client.get_item(TableName=table_name, Key=key, ConsistentRead=True).get("Item")
    if existing:
        return _duplicate_result(existing, payment.transaction_id)

    state = client.get_item(
        TableName=table_name, Key=state_key, ConsistentRead=True
    ).get("Item")
    if not state:
        raise PaymentPersistenceConflict("Operation payment state has not been initialized.")

    expected = {
        "expected_merchant_id": payment.merchant_id,
        "expected_qr_id": payment.qr_id,
        "merchant_bank_account_id": payment.bank_account_id,
        "expected_amount": format(payment.amount, "f"),
        "expected_currency": payment.currency.upper(),
    }
    state_mismatch = [
        field for field, value in expected.items()
        if _s(state, field) != value
    ]
    if state_mismatch:
        raise PaymentMismatch(
            "Provider transaction does not match the operation's authorized payment intent: "
            + ", ".join(state_mismatch)
        )

    now = datetime.now(timezone.utc).isoformat()
    transaction_item = {
        "operation_id": {"S": payment.operation_id},
        "record_key": {"S": f"PAYMENT#TX#{payment.transaction_id}"},
        "transaction_id": {"S": payment.transaction_id},
        "merchant_id": {"S": payment.merchant_id},
        "qr_id": {"S": payment.qr_id},
        "bank_account_id": {"S": payment.bank_account_id},
        "amount": {"S": format(payment.amount, "f")},
        "currency": {"S": payment.currency.upper()},
        "status": {"S": payment.status},
        "payment_method": {"S": payment.payment_method},
        "source_event_id": {"S": payment.source_event_id},
        "observed_at": {"S": payment.observed_at.astimezone(timezone.utc).isoformat()},
        "recorded_at": {"S": now},
        "epistemic_status": {"S": payment.epistemic_status.value},
    }

    if _s(state, "payment_status") == "PAID":
        transaction_item["classification"] = {"S": "OVERPAYMENT"}
        try:
            client.put_item(
                TableName=table_name,
                Item=transaction_item,
                ConditionExpression="attribute_not_exists(operation_id) AND attribute_not_exists(record_key)",
            )
            return PaymentRecordResult("OVERPAYMENT_RECORDED", payment.transaction_id, False)
        except client.exceptions.ConditionalCheckFailedException:
            existing = client.get_item(TableName=table_name, Key=key, ConsistentRead=True).get("Item")
            if existing and _s(existing, "transaction_id") == payment.transaction_id:
                return _duplicate_result(existing, payment.transaction_id)
            raise PaymentPersistenceConflict("Could not confirm durable duplicate transaction record.")

    if _s(state, "payment_status") != "PENDING" or _s(state, "fulfillment_status") != "HELD":
        raise PaymentPersistenceConflict("Operation is not in a payable, fulfillment-held state.")

    transaction_item["classification"] = {"S": "ACCEPTED"}
    try:
        client.transact_write_items(
            TransactItems=[
                {
                    "Put": {
                        "TableName": table_name,
                        "Item": transaction_item,
                        "ConditionExpression": "attribute_not_exists(operation_id) AND attribute_not_exists(record_key)",
                    }
                },
                {
                    "Update": {
                        "TableName": table_name,
                        "Key": state_key,
                        "UpdateExpression": (
                            "SET payment_status = :paid, accepted_transaction_id = :tx, "
                            "fulfillment_status = :release_ready, payment_observed_at = :observed"
                        ),
                        "ConditionExpression": (
                            "payment_status = :pending AND fulfillment_status = :held "
                            "AND expected_merchant_id = :merchant AND expected_qr_id = :qr "
                            "AND expected_amount = :amount AND expected_currency = :currency"
                        ),
                        "ExpressionAttributeValues": {
                            ":paid": {"S": "PAID"},
                            ":tx": {"S": payment.transaction_id},
                            ":release_ready": {"S": "RELEASE_READY"},
                            ":observed": {"S": payment.observed_at.astimezone(timezone.utc).isoformat()},
                            ":pending": {"S": "PENDING"},
                            ":held": {"S": "HELD"},
                            ":merchant": {"S": payment.merchant_id},
                            ":qr": {"S": payment.qr_id},
                            ":amount": {"S": format(payment.amount, "f")},
                            ":currency": {"S": payment.currency.upper()},
                        },
                    }
                },
            ]
        )
        return PaymentRecordResult("PAYMENT_ACCEPTED", payment.transaction_id, True)
    except client.exceptions.TransactionCanceledException as exc:
        existing = client.get_item(TableName=table_name, Key=key, ConsistentRead=True).get("Item")
        if existing and _s(existing, "transaction_id") == payment.transaction_id:
            return _duplicate_result(existing, payment.transaction_id)

        current_state = client.get_item(
            TableName=table_name, Key=state_key, ConsistentRead=True
        ).get("Item")
        if current_state and _s(current_state, "payment_status") == "PAID":
            transaction_item["classification"] = {"S": "OVERPAYMENT"}
            try:
                client.put_item(
                    TableName=table_name,
                    Item=transaction_item,
                    ConditionExpression="attribute_not_exists(operation_id) AND attribute_not_exists(record_key)",
                )
                return PaymentRecordResult("OVERPAYMENT_RECORDED", payment.transaction_id, False)
            except client.exceptions.ConditionalCheckFailedException:
                existing = client.get_item(TableName=table_name, Key=key, ConsistentRead=True).get("Item")
                if existing and _s(existing, "transaction_id") == payment.transaction_id:
                    return _duplicate_result(existing, payment.transaction_id)
        raise PaymentPersistenceConflict(
            "Payment transaction was not durably classified; do not acknowledge the webhook."
        ) from exc
