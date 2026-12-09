"""Tiered payment evidence intake. CEP structural checks never claim Banxico validation."""
from __future__ import annotations
import hashlib, json
from typing import Any, Mapping

class FinancialEvidenceError(ValueError): pass

def provider_evidence(*, webhook_payload: Mapping[str, Any], signature_valid: bool,
                      direct_status: str, provider_reference: str) -> dict[str, Any]:
    if signature_valid is not True: raise FinancialEvidenceError("A valid provider webhook signature is required.")
    if direct_status not in {"CONFIRMED", "SETTLED", "PENDING", "REJECTED"}:
        raise FinancialEvidenceError("Provider status is not recognized.")
    return {"level": 1, "type": "PROVIDER", "signature_valid": True,
            "direct_status": direct_status, "provider_reference": provider_reference,
            "payload_sha256": hashlib.sha256(json.dumps(webhook_payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest(),
            "evidence_status": "OBSERVED"}

def validate_cep_metadata(cep: Mapping[str, Any], *, signature_verifier: Any = None) -> dict[str, Any]:
    required = ("tracking_key", "payment_date", "originating_institution", "beneficiary_institution",
                "beneficiary_account", "amount", "original_chain", "digital_seal")
    missing = [key for key in required if not cep.get(key)]
    if missing:
        return {"level": 2, "type": "SPEI_CEP", "evidence_status": "INCOMPLETE",
                "missing_fields": missing, "cryptographic_status": "NOT_VERIFIED"}
    try:
        amount = float(cep["amount"])
        if not amount > 0: raise ValueError()
    except (TypeError, ValueError): raise FinancialEvidenceError("CEP amount must be positive.")
    verified = bool(signature_verifier and signature_verifier(cep["original_chain"], cep["digital_seal"]))
    return {"level": 2, "type": "SPEI_CEP", "tracking_key": str(cep["tracking_key"]),
            "payment_date": str(cep["payment_date"]), "originating_institution": str(cep["originating_institution"]),
            "beneficiary_institution": str(cep["beneficiary_institution"]),
            "amount": str(cep["amount"]), "cryptographic_status": "VALIDATED" if verified else "NOT_VERIFIED",
            "evidence_status": "OBSERVED" if verified else "STRUCTURALLY_VALID_NOT_CRYPTOGRAPHICALLY_VERIFIED",
            "cep_applicability_note": "Some same-institution CoDi transfers may not produce a SPEI CEP."}

def bank_originated_evidence(*, bank_reference: str, authorization_reference: str,
                             verified: bool) -> dict[str, Any]:
    if not bank_reference or not authorization_reference:
        raise FinancialEvidenceError("Bank reference and explicit authorization reference are required.")
    return {"level": 3, "type": "BANK_ORIGINATED", "bank_reference": bank_reference,
            "authorization_reference": authorization_reference,
            "evidence_status": "OBSERVED" if verified is True else "NOT_VERIFIED"}


def persist_financial_evidence(*, client: Any, table_name: str, operation_id: str,
                               evidence_id: str, evidence: Mapping[str, Any]) -> None:
    """Persist a private tiered evidence record for inclusion in the Reality Passport."""
    if not operation_id or not evidence_id or evidence.get("level") not in {1, 2, 3}:
        raise FinancialEvidenceError("Operation, evidence identity and supported evidence level are required.")
    encoded = json.dumps(dict(evidence), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    client.put_item(TableName=table_name, Item={
        "operation_id": {"S": operation_id},
        "record_key": {"S": "FINANCIAL_EVIDENCE#" + evidence_id},
        "evidence_id": {"S": evidence_id},
        "evidence_level": {"N": str(evidence["level"])},
        "evidence_type": {"S": str(evidence.get("type", "UNKNOWN"))},
        "evidence_status": {"S": str(evidence.get("evidence_status", "NOT_VERIFIED"))},
        "evidence_json": {"S": encoded},
        "recorded_at": {"S": __import__("datetime").datetime.now(__import__("datetime").timezone.utc).isoformat()},
    }, ConditionExpression="attribute_not_exists(operation_id) AND attribute_not_exists(record_key)")
