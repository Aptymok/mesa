from datetime import datetime, timezone, timedelta
import pytest
from mesa.observatory import calculate_observatory
from mesa.public_evidence import build_public_evidence_record, validate_public_record, PublicEvidenceError
from mesa.financial_evidence import validate_cep_metadata, provider_evidence
from mesa.qr_automation import maybe_issue_authorized_qr

def test_observatory_does_not_count_agent_response_as_completion():
    events = [
      {"operation_id":"op1","event_type":"REQUEST_RECORDED","occurred_at":"2026-12-01T10:00:00+00:00"},
      {"operation_id":"op1","event_type":"AGENT_RUN_RECORDED","occurred_at":"2026-12-01T10:01:00+00:00","payload":{"summary":"done"}},
    ]
    m = calculate_observatory(events)["metrics"]
    assert m["operations_recorded"]["value"] == 1
    assert m["reconstructed"]["value"] == 0
    assert m["verified_payments"]["value"] == 0

def test_public_record_requires_consent_and_exposes_only_allowlist():
    ev = [{"event_type":"AGENT_RUN_RECORDED","occurred_at":"2026-12-01T10:00:00Z","event_hash":"abc",
           "payload":{"prompt_snapshot":"private","executions":[{"agent_id":"buyer","agent_version":"1","model":"x","prompt":"secret","email":"x"}]}}]
    consent={"authorized":True,"authorized_at":"2026-12-01T09:00:00Z","scope":"timeline","operation_id":"op"}
    record=build_public_evidence_record(operation_id="op",reference="MESA-ABCDEF123456",events=ev,chain_status="VALID",consent=consent)
    assert validate_public_record(record)
    assert "prompt" not in str(record).lower()
    with pytest.raises(PublicEvidenceError):
        build_public_evidence_record(operation_id="op",reference="MESA-ABCDEF123456",events=ev,chain_status="VALID",consent={"authorized":False})

def test_cep_is_not_claimed_cryptographically_verified_without_verifier():
    cep={k:"x" for k in ("tracking_key","payment_date","originating_institution","beneficiary_institution","beneficiary_account","amount","original_chain","digital_seal")}
    cep["amount"]="100.00"
    result=validate_cep_metadata(cep)
    assert result["cryptographic_status"] == "NOT_VERIFIED"
    assert result["evidence_status"] == "STRUCTURALLY_VALID_NOT_CRYPTOGRAPHICALLY_VERIFIED"

def test_provider_evidence_requires_signature():
    with pytest.raises(ValueError): provider_evidence(webhook_payload={},signature_valid=False,direct_status="SETTLED",provider_reference="p")

def test_qr_auto_issue_requires_three_matching_authorities_and_terms():
    now=datetime.now(timezone.utc)
    exp=(now+timedelta(minutes=5)).isoformat()
    offer={"status":"CONFIRMED_BY_MERCHANT","operation_id":"op","offer_id":"off","merchant_id":"mer","amount":"100","currency":"MXN","expires_at":exp}
    auth={"active":True,"operation_id":"op","offer_id":"off","amount":"100","currency":"MXN","expires_at":exp}
    account={"authorized":True,"operation_id":"op","merchant_id":"mer","amount":"100","currency":"MXN","expires_at":exp}
    calls=[]
    result=maybe_issue_authorized_qr(offer=offer,buyer_authorization=auth,merchant_account=account,issue_qr=lambda: calls.append("issued") or "qr",now=now)
    assert result["issued"] and calls == ["issued"] and result["payer_bank_app_authorization_required"]
    account["amount"]="99"
    result=maybe_issue_authorized_qr(offer=offer,buyer_authorization=auth,merchant_account=account,issue_qr=lambda: calls.append("bad"),now=now)
    assert not result["issued"] and calls == ["issued"]


def test_observatory_marks_metrics_not_observed_without_supporting_source_events():
    result = calculate_observatory([{"operation_id":"op","event_type":"REQUEST_CREATED","occurred_at":"2026-12-01T10:00:00+00:00"}])
    assert result["metrics"]["operations_recorded"]["evidence_status"] == "OBSERVED"
    assert result["metrics"]["reconstructed"]["evidence_status"] == "NOT_OBSERVED"
    assert result["metrics"]["valid_event_chains"]["evidence_status"] == "NOT_OBSERVED"


def test_observatory_api_normalizes_only_durably_accepted_payment_records():
    from mesa.product_evidence_api import decode_event
    payment = {"operation_id":{"S":"op"},"record_key":{"S":"PAYMENT#TX#tx"},"classification":{"S":"ACCEPTED"},"status":{"S":"PAID"},"epistemic_status":{"S":"OBSERVED"},"observed_at":{"S":"2026-12-01T10:00:00+00:00"}}
    decoded = decode_event(payment)
    assert decoded["event_type"] == "PAYMENT_PROVIDER_VERIFIED"
    assert decoded["payload"]["signature_valid"] is True
    payment["classification"] = {"S":"OVERPAYMENT"}
    assert decode_event(payment) is None


def test_observatory_api_reads_persisted_authorization_revocation_records():
    from mesa.product_evidence_api import decode_event
    record = {"operation_id":{"S":"op"},"record_key":{"S":"AUTH_REVOCATION#auth"},"revoked_at":{"S":"2026-12-01T10:00:00+00:00"}}
    assert decode_event(record)["event_type"] == "AUTHORIZATION_REVOKED"


def test_financial_evidence_is_persisted_as_private_passport_record():
    from mesa.financial_evidence import persist_financial_evidence
    class DB:
        def __init__(self): self.item = None
        def put_item(self, **kwargs): self.item = kwargs["Item"]
    db = DB()
    persist_financial_evidence(client=db, table_name="mesa", operation_id="op", evidence_id="cep-1",
        evidence={"level":2,"type":"SPEI_CEP","evidence_status":"STRUCTURALLY_VALID_NOT_CRYPTOGRAPHICALLY_VERIFIED","cryptographic_status":"NOT_VERIFIED"})
    assert db.item["record_key"]["S"] == "FINANCIAL_EVIDENCE#cep-1"
    assert db.item["evidence_status"]["S"] == "STRUCTURALLY_VALID_NOT_CRYPTOGRAPHICALLY_VERIFIED"
