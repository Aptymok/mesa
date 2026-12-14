import json
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

import mesa.needs_automation as automation
from mesa.contracts import Actor
from mesa.needs_automation import NeedAutomationError, coordinate_need


def actor():
    return Actor(
        actor_id="buyer-1", role="buyer",
        verified_at=datetime(2026, 12, 9, tzinfo=timezone.utc),
        contact_reference="buyer", identity_provider="cognito",
    )


class NeedDB:
    def __init__(self, owner="buyer-1"):
        self.owner = owner
        self.transactions = []
    def get_item(self, **kwargs):
        if kwargs["Key"]["record_key"]["S"] == "NEED_HEAD":
            return {"Item": {"head_hash": {"S": "a" * 64}}}
        return {"Item": {
            "created_by": {"S": self.owner}, "owner_role": {"S": "buyer"},
            "owner_organization_id": {"S": ""}, "need_status": {"S": "OPEN"},
            "criticality": {"S": "RED"}, "description": {"S": "20 cajas de papel"},
            "quantity": {"N": "20"}, "unit": {"S": "cajas"},
            "currency": {"S": "MXN"}, "search_status": {"S": "IN_PROGRESS"},
            "search_deadline_at": {"S": "2026-12-09T10:10:00+00:00"},
        }}
    def transact_write_items(self, **kwargs):
        self.transactions.append(kwargs["TransactItems"])


def test_need_coordination_uses_registered_runtime_and_need_head(monkeypatch):
    captured = {}
    class Gateway:
        def __init__(self, **kwargs):
            captured["gateway"] = kwargs
    class Runtime:
        def __init__(self, **kwargs):
            captured["runtime"] = kwargs
        def run(self, **kwargs):
            captured["run"] = kwargs
            return SimpleNamespace(
                run_id="run-1", status="COMPLETED",
                final_output={"summary": "Plan prepared", "findings": [],
                              "next_agent_id": None, "blockers": []},
                blockers=(), executions=(), handoffs=(),
            )
    monkeypatch.setattr(automation, "OpenAICompatibleGateway", Gateway)
    monkeypatch.setattr(automation, "AgentRuntime", Runtime)
    db = NeedDB()
    result = coordinate_need(
        client=db, table_name="mesa",
        secrets_client=SimpleNamespace(get_secret_value=lambda **kwargs: {
            "SecretString": json.dumps({
                "endpoint": "https://models.example.test/v1",
                "model": "model-1", "api_key": "secret",
            })
        }),
        model_gateway_secret_arn="model-secret", need_id="need-1", actor=actor(),
    )
    assert captured["run"]["initial_agent"] == "coordinator"
    assert len(db.transactions) == 1
    records = [next(iter(item.values())) for item in db.transactions[0]]
    event_record = next(item["Item"] for item in records if "Item" in item and item["Item"].get("event_type", {}).get("S") == "AGENT_RUN_RECORDED")
    run_record = next(item["Item"] for item in records if "Item" in item and item["Item"].get("record_key", {}).get("S", "").startswith("AGENT_RUN#"))
    assert event_record["previous_event_hash"]["S"] == "a" * 64
    assert len(event_record["event_hash"]["S"]) == 64
    assert run_record["initiated_by_id"]["S"] == "buyer-1"
    assert result["event_hash"] == event_record["event_hash"]["S"]
    assert result["supplier_search_performed"] is False
    assert result["payment_authorized"] is False
    assert result["fulfillment_started"] is False


def test_need_coordination_rejects_non_owner_before_secret_or_model_call(monkeypatch):
    class NoSecret:
        def get_secret_value(self, **kwargs):
            raise AssertionError("Non-owner must be rejected before secret access.")
    with pytest.raises(NeedAutomationError, match="owner"):
        coordinate_need(
            client=NeedDB(owner="someone-else"), table_name="mesa",
            secrets_client=NoSecret(), model_gateway_secret_arn="secret",
            need_id="need-1", actor=actor(),
        )


def test_need_coordination_rejects_closed_need():
    db = NeedDB()
    original = db.get_item
    def closed(**kwargs):
        result = original(**kwargs)
        result["Item"]["need_status"] = {"S": "COMPLETED"}
        return result
    db.get_item = closed
    with pytest.raises(NeedAutomationError, match="open"):
        coordinate_need(
            client=db, table_name="mesa",
            secrets_client=SimpleNamespace(get_secret_value=lambda **kwargs: {}),
            model_gateway_secret_arn="secret", need_id="need-1", actor=actor(),
        )


def test_linked_need_search_persists_even_without_model_credentials(monkeypatch):
    db = NeedDB()
    original = db.get_item
    def linked(**kwargs):
        value = original(**kwargs)
        if kwargs["Key"]["record_key"]["S"] == "NEED_STATE":
            value["Item"]["linked_operation_id"] = {"S": "op-1"}
            value["Item"]["preferences"] = {"S": "Black, 2 meters"}
        return value
    db.get_item = linked
    monkeypatch.setattr(automation, "build_operation_passport", lambda **kwargs: {
        "event_chain_status": "VALID", "state": {"buyer_id": "buyer-1"}
    })
    def search(**kwargs):
        assert kwargs["preferences"] == "Black, 2 meters"
        return {"query": kwargs["query"], "declared_preferences": {"value": kwargs["preferences"]},
                "results": [{"provider": "shopify_global_catalog", "candidates": [{"variant_id": "v1"}]}], "errors": []}
    monkeypatch.setattr(automation, "discover_products", search)
    captured = {}
    def append(**kwargs):
        captured.update(kwargs)
        return {"event_hash": "b" * 64}
    monkeypatch.setattr(automation, "append_operation_event", append)
    result = coordinate_need(client=db, table_name="mesa", secrets_client=None,
        model_gateway_secret_arn="", need_id="need-1", actor=actor())
    assert captured["operation_id"] == "op-1"
    assert captured["event_type"] == "SUPPLIER_DISCOVERY_RETURNED"
    assert captured["payload"]["merchant_offer_confirmed"] is False
    assert result["supplier_search_observed"] is True
    assert result["run_status"] == "SEARCH_COMPLETED_MODEL_UNAVAILABLE"
    assert result["execution_count"] == 0
    assert result["payment_authorized"] is False
