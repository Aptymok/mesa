from datetime import datetime, timezone

import pytest

from mesa.contracts import Actor
from mesa.needs import NeedError, change_criticality, complete_need, create_need


class RecordingDynamo:
    def __init__(self):
        self.transactions = []
        self.items = {}

    def transact_write_items(self, **kwargs):
        self.transactions.append(kwargs)

    def get_item(self, *, TableName, Key, ConsistentRead):
        key = (Key["operation_id"]["S"], Key["record_key"]["S"])
        return {"Item": self.items.get(key)}


def human():
    return Actor(
        actor_id="human-1",
        role="merchant_owner",
        verified_at=datetime(2026, 12, 5, tzinfo=timezone.utc),
        contact_reference="owner@example.test",
        organization_id="merchant-1",
        identity_provider="cognito",
    )


def test_human_can_create_red_need_with_atomic_evidence_records():
    db = RecordingDynamo()
    result = create_need(
        client=db,
        table_name="mesa-operation-events",
        actor=human(),
        description="Falta jamón",
        quantity=15,
        unit="kg",
        criticality="RED",
        now=datetime(2026, 12, 5, tzinfo=timezone.utc),
    )
    assert result["criticality"] == "RED"
    assert len(db.transactions) == 1
    assert len(db.transactions[0]["TransactItems"]) == 3


def test_agent_actor_cannot_create_need_or_assign_criticality():
    db = RecordingDynamo()
    agent = Actor(
        actor_id="agent-1",
        role="agent",
        verified_at=datetime(2026, 12, 5, tzinfo=timezone.utc),
        contact_reference="agent",
        identity_provider="mesa-agent",
    )
    with pytest.raises(NeedError):
        create_need(
            client=db, table_name="mesa-operation-events", actor=agent,
            description="Falta jamón", quantity=15, unit="kg", criticality="RED",
        )
    assert db.transactions == []


def test_green_is_not_a_criticality():
    with pytest.raises(NeedError):
        create_need(
            client=RecordingDynamo(), table_name="mesa-operation-events", actor=human(),
            description="Falta jamón", quantity=15, unit="kg", criticality="GREEN",
        )


def test_criticality_change_requires_need_creator_and_existing_chain():
    db = RecordingDynamo()
    need_id = "need-123"
    partition = f"NEED#{need_id}"
    db.items[(partition, "NEED_STATE")] = {
        "created_by": {"S": "human-1"},
        "owner_role": {"S": "merchant_owner"},
        "owner_organization_id": {"S": "merchant-1"},
        "need_status": {"S": "OPEN"},
        "criticality": {"S": "YELLOW"},
    }
    db.items[(partition, "NEED_HEAD")] = {"head_hash": {"S": "previous-hash"}}
    result = change_criticality(
        client=db, table_name="mesa-operation-events", actor=human(),
        need_id=need_id, criticality="RED",
        now=datetime(2026, 12, 5, tzinfo=timezone.utc),
    )
    assert result["criticality"] == "RED"
    assert len(db.transactions[0]["TransactItems"]) == 3


def test_another_human_cannot_change_need_criticality():
    db = RecordingDynamo()
    partition = "NEED#need-123"
    db.items[(partition, "NEED_STATE")] = {
        "created_by": {"S": "different-human"},
        "owner_role": {"S": "merchant_owner"},
        "owner_organization_id": {"S": "merchant-1"},
        "need_status": {"S": "OPEN"},
        "criticality": {"S": "YELLOW"},
    }
    db.items[(partition, "NEED_HEAD")] = {"head_hash": {"S": "previous-hash"}}
    with pytest.raises(NeedError):
        change_criticality(
            client=db, table_name="mesa-operation-events", actor=human(),
            need_id="need-123", criticality="RED",
        )
    assert db.transactions == []



def test_same_human_cannot_mutate_need_owned_by_another_merchant():
    db = RecordingDynamo()
    partition = "NEED#need-foreign-merchant"
    db.items[(partition, "NEED_STATE")] = {
        "created_by": {"S": "human-1"},
        "owner_role": {"S": "merchant_owner"},
        "owner_organization_id": {"S": "merchant-2"},
        "need_status": {"S": "OPEN"},
        "criticality": {"S": "YELLOW"},
    }
    db.items[(partition, "NEED_HEAD")] = {"head_hash": {"S": "previous-hash"}}
    with pytest.raises(NeedError, match="different merchant organization"):
        change_criticality(
            client=db, table_name="mesa-operation-events", actor=human(),
            need_id="need-foreign-merchant", criticality="RED",
        )
    assert db.transactions == []



def test_completion_requires_owner_scope_and_persists_human_declaration():
    db = RecordingDynamo()
    partition = "NEED#need-complete"
    db.items[(partition, "NEED_STATE")] = {
        "created_by": {"S": "human-1"},
        "owner_role": {"S": "merchant_owner"},
        "owner_organization_id": {"S": "merchant-1"},
        "need_status": {"S": "OPEN"},
        "criticality": {"S": "RED"},
    }
    db.items[(partition, "NEED_HEAD")] = {"head_hash": {"S": "previous-hash"}}
    result = complete_need(
        client=db, table_name="mesa-operation-events", actor=human(),
        need_id="need-complete", evidence_reference="merchant-order:fulfilled-123",
        now=datetime(2026, 12, 5, tzinfo=timezone.utc),
    )
    assert result["need_status"] == "COMPLETED"
    assert result["criticality_display"] == "GREEN"
    assert result["evidence_reference"] == "merchant-order:fulfilled-123"
    assert len(db.transactions[0]["TransactItems"]) == 3
    state_update = db.transactions[0]["TransactItems"][0]["Update"]
    assert "owner_role = :owner_role" in state_update["ConditionExpression"]
    assert state_update["ExpressionAttributeValues"][":owner_org"] == {"S": "merchant-1"}


def test_dual_role_buyer_need_does_not_inherit_merchant_organization():
    db = RecordingDynamo()
    dual_role_buyer = Actor(
        actor_id="human-dual",
        role="buyer",
        verified_at=datetime(2026, 12, 5, tzinfo=timezone.utc),
        contact_reference="dual@example.test",
        organization_id="merchant-1",
        identity_provider="cognito",
        roles=frozenset({"buyer", "merchant_owner"}),
    )
    create_need(
        client=db,
        table_name="mesa-operation-events",
        actor=dual_role_buyer,
        description="Falta jamón",
        quantity=15,
        unit="kg",
        criticality="RED",
        now=datetime(2026, 12, 5, tzinfo=timezone.utc),
    )
    state_put = db.transactions[0]["TransactItems"][0]["Put"]["Item"]
    assert state_put["owner_role"] == {"S": "buyer"}
    assert state_put["owner_organization_id"] == {"S": ""}
