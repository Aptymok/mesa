"""Evidence-gated recovery of Pey payments missed by webhooks."""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Callable, Iterable

from mesa.pey_client import PeyClient, PeyTransaction


@dataclass(frozen=True, slots=True)
class PeyReconciliationTarget:
    operation_id: str
    merchant_id: str
    qr_id: str | None
    expected_amount: str
    currency: str
    bank_account_id: str | None = None


class PeyPaymentReconciler:
    def __init__(self, *, dynamodb: Any, table_name: str,
                 client_loader: Callable[[str], PeyClient],
                 append_event: Callable[..., Any],
                 payment_recorder: Callable[[PeyReconciliationTarget, PeyTransaction], Any] | None = None):
        self.db, self.table = dynamodb, table_name
        self.client_loader, self.append_event = client_loader, append_event
        self.payment_recorder = payment_recorder

    @staticmethod
    def _operation_reference(transaction: PeyTransaction) -> str | None:
        metadata = transaction.raw.get("metadata")
        if isinstance(metadata, dict):
            value = metadata.get("mesaOperationId")
            if isinstance(value, str) and value:
                return value
        return None

    def _matches(self, transaction: PeyTransaction, target: PeyReconciliationTarget) -> bool:
        if transaction.status.upper() != "PAID":
            return False
        if transaction.amount != Decimal(target.expected_amount):
            return False
        if transaction.currency.upper() != target.currency.upper():
            return False
        if target.qr_id and transaction.payable_id == target.qr_id:
            return True
        if not target.qr_id and target.bank_account_id:
            # The bank-account list endpoint is already scoped to this registered account;
            # the individual transaction GET below independently confirms transaction identity.
            return self._operation_reference(transaction) == target.operation_id
        return self._operation_reference(transaction) == target.operation_id

    def reconcile(self, *, targets: Iterable[PeyReconciliationTarget],
                   max_pages: int = 10) -> dict[str, Any]:
        accepted, ignored, errors = [], [], []
        for target in targets:
            client = self.client_loader(target.merchant_id)
            try:
                if target.qr_id:
                    candidates = list(client.iter_qr_transactions(target.qr_id, max_pages=max_pages))
                elif target.bank_account_id:
                    candidates = list(client.iter_bank_account_transactions(target.bank_account_id, max_pages=max_pages))
                else:
                    raise ValueError("A persisted QR or merchant bank account reference is required.")
                for candidate in candidates:
                    if not self._matches(candidate, target):
                        ignored.append(candidate.transaction_id)
                        continue
                    # Individual provider read-back is mandatory; list results alone cannot settle payment.
                    observed = client.get_transaction(candidate.transaction_id)
                    if (observed.transaction_id != candidate.transaction_id
                        or observed.status.upper() != "PAID"
                        or observed.amount != Decimal(target.expected_amount)
                        or observed.currency.upper() != target.currency.upper()
                        or observed.payable_id != candidate.payable_id):
                        raise RuntimeError("Pey individual transaction read-back did not match the candidate.")
                    if self.payment_recorder is not None:
                        classification = self.payment_recorder(target, observed)
                        if classification not in {
                            "PAYMENT_ACCEPTED", "DUPLICATE_ACCEPTED",
                            "OVERPAYMENT_RECORDED", "DUPLICATE_OVERPAYMENT",
                        }:
                            ignored.append(observed.transaction_id)
                            continue
                        event_type = (
                            "PEY_ADDITIONAL_PAYMENT_CLASSIFIED_AS_OVERPAYMENT"
                            if classification in {"OVERPAYMENT_RECORDED", "DUPLICATE_OVERPAYMENT"}
                            else "PEY_PAYMENT_RECOVERED_BY_RECONCILIATION"
                        )
                        self.append_event(operation_id=target.operation_id,
                            event_type=event_type,
                            actor_id="provider:pey", payload={
                                "merchant_id": target.merchant_id, "transaction_id": observed.transaction_id,
                                "qr_id": target.qr_id, "bank_account_id": target.bank_account_id,
                                "amount": str(observed.amount), "currency": observed.currency,
                                "provider_status": observed.status,
                                "source_reference": "pey:individual-transaction-readback",
                                "payment_authority": "record_verified_payment+transition_operation_state",
                                "epistemic_status": "OBSERVED",
                            })
                        accepted.append(observed.transaction_id)
                        continue
                    key = f"PAYMENT#TX#{observed.transaction_id}"
                    existing = self.db.get_item(TableName=self.table, Key={
                        "operation_id": {"S": target.operation_id}, "record_key": {"S": key},
                    }, ConsistentRead=True).get("Item")
                    if existing:
                        if existing.get("classification", {}).get("S") != "ACCEPTED":
                            raise RuntimeError("Existing transaction identity has a conflicting persisted classification.")
                        ignored.append(observed.transaction_id)
                        continue
                    self.db.put_item(TableName=self.table, Item={
                        "operation_id": {"S": target.operation_id}, "record_key": {"S": key},
                        "transaction_id": {"S": observed.transaction_id},
                        "merchant_id": {"S": target.merchant_id}, "qr_id": {"S": target.qr_id},
                        "amount": {"S": str(observed.amount)}, "currency": {"S": observed.currency},
                        "provider_status": {"S": observed.status}, "classification": {"S": "ACCEPTED"},
                        "epistemic_status": {"S": "OBSERVED"},
                        "source_reference": {"S": "pey:individual-transaction-readback"},
                    }, ConditionExpression="attribute_not_exists(operation_id) AND attribute_not_exists(record_key)")
                    self.append_event(operation_id=target.operation_id,
                        event_type="PEY_PAYMENT_RECOVERED_BY_RECONCILIATION",
                        actor_id="provider:pey", payload={
                            "merchant_id": target.merchant_id, "transaction_id": observed.transaction_id,
                            "qr_id": target.qr_id, "amount": str(observed.amount),
                            "currency": observed.currency, "provider_status": observed.status,
                            "source_reference": "pey:individual-transaction-readback",
                            "epistemic_status": "OBSERVED",
                        })
                    accepted.append(observed.transaction_id)
            except Exception as exc:
                errors.append({"operation_id": target.operation_id, "error_class": type(exc).__name__})
                self.append_event(operation_id=target.operation_id,
                    event_type="PEY_PAYMENT_RECONCILIATION_FAILED", actor_id="provider:pey",
                    payload={"merchant_id": target.merchant_id, "error_class": type(exc).__name__,
                             "epistemic_status": "UNKNOWN"})
        return {"accepted_transaction_ids": accepted, "ignored_transaction_ids": ignored,
                "errors": errors, "epistemic_status": "OBSERVED" if accepted else "UNKNOWN"}
