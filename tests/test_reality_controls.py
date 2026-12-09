from datetime import datetime, timezone

import pytest

from mesa.reality_controls import (
    access_audit_record,
    add_months,
    completeness_diagnostics,
    passport_access_decision,
    retention_record,
    sanitize_trace,
    trace_envelope,
)


def test_trace_envelope_records_provenance_and_redacts_secrets():
    trace = trace_envelope(
        user_id="buyer-1", user_role="buyer",
        agent_id="catalog_researcher", agent_version="1.2",
        agent_responsibility="read-only catalog review",
        model_provider="provider-x", model_name="model-y", model_version="2026-12",
        prompt_input={"task": "find item", "api_key": "sk_secret_value_123456789"},
        response_output={"summary": "contact juan@example.com"},
        tools=[{"name": "catalog.search", "arguments": {"access_token": "secret"}}],
        mcp={"server": "merchant-mcp", "version": "1", "permissions": ["catalog.read"],
             "result": {"authorization": "Bearer abcdef123456"}},
        store={"url": "https://shop.example", "id": "store-1", "platform": "generic"},
        decision={"status": "RECOMMEND_REVIEW"},
    )
    assert trace["user"] == {"id": "buyer-1", "role": "buyer"}
    assert trace["prompt_input"]["api_key"] == "[REDACTED]"
    assert trace["tools"][0]["arguments"]["access_token"] == "[REDACTED]"
    assert "[REDACTED]" in trace["mcp"]["result"]["authorization"]
    assert "[REDACTED_EMAIL]" in trace["response_output"]["summary"]


def test_sanitize_trace_redacts_bearer_and_nested_secret_keys():
    result = sanitize_trace({"headers": {"Authorization": "Bearer abc.def"},
                             "nested": [{"client_secret": "do-not-store"}]})
    assert result["headers"]["Authorization"] == "[REDACTED]"
    assert result["nested"][0]["client_secret"] == "[REDACTED]"


def test_six_month_retention_uses_calendar_months_and_never_less_than_six():
    created = datetime(2026, 8, 31, 12, tzinfo=timezone.utc)
    assert add_months(created, 6) == datetime(2027, 2, 28, 12, tzinfo=timezone.utc)
    policy = retention_record(created)
    assert policy["retention_months"] == "6"
    assert policy["retention_until"].startswith("2027-02-28")
    with pytest.raises(ValueError, match="six"):
        retention_record(created, retention_months=5)


def test_passport_access_is_participant_scoped_or_evidence_admin():
    passport = {"buyer_id": "buyer-1", "merchant_id": "merchant-1",
                "merchant_owner_actor_id": "owner-1"}
    assert passport_access_decision({"actor_id": "buyer-1", "roles": ["buyer"]}, passport)
    assert passport_access_decision({"actor_id": "owner-1", "roles": ["merchant_owner"]}, passport)
    assert passport_access_decision({"actor_id": "auditor", "roles": ["evidence_admin"]}, passport)
    assert not passport_access_decision({"actor_id": "intruder", "roles": ["buyer"]}, passport)
    assert not passport_access_decision({"actor_id": "buyer-1", "roles": ["agent"]}, passport)


def test_access_audit_records_allow_and_deny_decisions():
    record = access_audit_record(actor_id="intruder", roles=["buyer"],
        operation_id="op-1", decision="DENY",
        occurred_at=datetime(2026, 12, 9, tzinfo=timezone.utc))
    assert record["event_type"] == "PASSPORT_ACCESS_AUDITED"
    assert record["decision"] == "DENY"


def test_completion_requires_provider_report_and_buyer_owned_evidence():
    incomplete = completeness_diagnostics(
        [{"event_type": "PAYMENT_ACCEPTED"}],
        operation_status="COMPLETED", chain_status="VALID")
    assert incomplete["completeness_status"] == "CONTRADICTED"
    assert "PROVIDER_FULFILLMENT_REPORT" in incomplete["missing_required_events"]
    assert "BUYER_OWN_EVIDENCE_CONFIRMATION" in incomplete["missing_required_events"]
    complete = completeness_diagnostics(
        [{"event_type": "FULFILLMENT_EXECUTOR_STARTED"},
         {"event_type": "PROVIDER_FULFILLMENT_REPORTED"},
         {"event_type": "BUYER_EVIDENCE_CONFIRMED"}],
        operation_status="COMPLETED", chain_status="VALID")
    assert complete["missing_required_events"] == []
    assert complete["completeness_status"] == "NOT_ASSESSED"


def test_invalid_chain_is_reported_as_contradicted():
    result = completeness_diagnostics([], operation_status="REQUESTED", chain_status="CONTRADICTED")
    assert result["completeness_status"] == "CONTRADICTED"
    assert result["contradictions"] == ["EVENT_CHAIN_CONTRADICTED"]


def test_passport_access_audit_is_durably_written_with_allow_or_deny():
    from mesa.reality_controls import persist_passport_access_audit

    class Store:
        def __init__(self):
            self.items = []
        def put_item(self, **kwargs):
            self.items.append(kwargs["Item"])

    store = Store()
    result = persist_passport_access_audit(
        client=store, table_name="mesa", actor_id="outsider", roles=["buyer"],
        operation_id="op-9", decision="DENY",
        occurred_at=datetime(2026, 12, 9, tzinfo=timezone.utc),
    )
    assert result["decision"] == "DENY"
    assert store.items[0]["operation_id"]["S"] == "ACCESS_AUDIT#op-9"
    assert store.items[0]["event_type"]["S"] == "PASSPORT_ACCESS_AUDITED"


def test_sanitize_trace_redacts_structured_phone_and_contact_fields():
    result = sanitize_trace({
        "phone_number": "+52 449 123 4567",
        "mobile": "449-123-4567",
        "contact": {"telephone": "4491234567"},
    })
    assert result["phone_number"] == "[REDACTED_CONTACT]"
    assert result["mobile"] == "[REDACTED_CONTACT]"
    assert result["contact"]["telephone"] == "[REDACTED_CONTACT]"
