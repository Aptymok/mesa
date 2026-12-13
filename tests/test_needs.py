from datetime import datetime, timezone

import pytest

from mesa.contracts import Actor
from mesa.needs import NeedError, change_criticality, complete_need, create_need, record_search_result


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



def test_red_need_starts_ten_minute_search_window():
    db = RecordingDynamo()
    started = datetime(2026, 12, 6, 10, 0, tzinfo=timezone.utc)
    result = create_need(
        client=db, table_name="mesa-operation-events", actor=human(),
        description="Falta hielo", quantity=4, unit="bolsas", criticality="RED",
        now=started,
    )
    state = db.transactions[0]["TransactItems"][0]["Put"]["Item"]
    assert state["search_started_at"] == {"S": started.isoformat()}
    assert state["search_deadline_at"] == {"S": "2026-12-06T10:10:00+00:00"}
    assert state["search_status"] == {"S": "IN_PROGRESS"}
    assert result["search_deadline_at"] == "2026-12-06T10:10:00+00:00"


def _search_state(started_at, deadline_at):
    return {
        "created_by": {"S": "human-1"},
        "owner_role": {"S": "merchant_owner"},
        "owner_organization_id": {"S": "merchant-1"},
        "need_status": {"S": "OPEN"},
        "criticality": {"S": "RED"},
        "search_status": {"S": "IN_PROGRESS"},
        "search_started_at": {"S": started_at},
        "search_deadline_at": {"S": deadline_at},
    }


def test_search_result_records_elapsed_time_and_meets_red_sla():
    db = RecordingDynamo()
    partition = "NEED#need-search-fast"
    db.items[(partition, "NEED_STATE")] = _search_state(
        "2026-12-06T10:00:00+00:00", "2026-12-06T10:10:00+00:00"
    )
    db.items[(partition, "NEED_HEAD")] = {"head_hash": {"S": "previous-hash"}}
    result = record_search_result(
        client=db, table_name="mesa-operation-events", actor=human(),
        need_id="need-search-fast", result="FOUND",
        evidence_reference="catalog-observation:shopify:variant-123",
        now=datetime(2026, 12, 6, 10, 9, tzinfo=timezone.utc),
    )
    assert result["search_elapsed_seconds"] == 540
    assert result["search_sla_status"] == "WITHIN_SLA"
    assert result["search_result"] == "FOUND"
    assert len(db.transactions[0]["TransactItems"]) == 3
    event_put = db.transactions[0]["TransactItems"][2]["Put"]["Item"]
    assert event_put["event_type"] == {"S": "NEED_SEARCH_RESULT_RECORDED"}


def test_search_result_records_sla_breach_without_rewriting_history():
    db = RecordingDynamo()
    partition = "NEED#need-search-late"
    db.items[(partition, "NEED_STATE")] = _search_state(
        "2026-12-06T10:00:00+00:00", "2026-12-06T10:10:00+00:00"
    )
    db.items[(partition, "NEED_HEAD")] = {"head_hash": {"S": "previous-hash"}}
    result = record_search_result(
        client=db, table_name="mesa-operation-events", actor=human(),
        need_id="need-search-late", result="NOT_FOUND",
        evidence_reference="search-log:run-456",
        now=datetime(2026, 12, 6, 10, 12, tzinfo=timezone.utc),
    )
    assert result["search_elapsed_seconds"] == 720
    assert result["search_sla_status"] == "BREACHED"


def test_search_result_cannot_be_recorded_twice():
    db = RecordingDynamo()
    partition = "NEED#need-search-closed"
    state = _search_state("2026-12-06T10:00:00+00:00", "2026-12-06T10:10:00+00:00")
    state["search_status"] = {"S": "CLOSED"}
    db.items[(partition, "NEED_STATE")] = state
    db.items[(partition, "NEED_HEAD")] = {"head_hash": {"S": "previous-hash"}}
    with pytest.raises(NeedError, match="already closed"):
        record_search_result(
            client=db, table_name="mesa-operation-events", actor=human(),
            need_id="need-search-closed", result="FOUND",
            evidence_reference="search-log:run-789",
            now=datetime(2026, 12, 6, 10, 5, tzinfo=timezone.utc),
        )
    assert db.transactions == []



def test_expired_red_search_can_still_record_late_human_outcome():
    db = RecordingDynamo()
    partition = "NEED#need-search-expired"
    state = _search_state(
        "2026-12-06T10:00:00+00:00", "2026-12-06T10:10:00+00:00"
    )
    state["search_status"] = {"S": "EXPIRED"}
    db.items[(partition, "NEED_STATE")] = state
    db.items[(partition, "NEED_HEAD")] = {"head_hash": {"S": "expiry-event-hash"}}
    result = record_search_result(
        client=db, table_name="mesa-operation-events", actor=human(),
        need_id="need-search-expired", result="FOUND",
        evidence_reference="catalog-observation:woocommerce:product-88",
        now=datetime(2026, 12, 6, 10, 14, tzinfo=timezone.utc),
    )
    assert result["search_sla_status"] == "BREACHED"
    assert result["search_elapsed_seconds"] == 840
    update = db.transactions[0]["TransactItems"][0]["Update"]
    assert ":expired" in update["ExpressionAttributeValues"]
    assert update["ExpressionAttributeValues"][":due_partition"] == {"S": "RED_CLOSED"}


def test_non_red_need_is_excluded_from_sparse_deadline_index():
    db = RecordingDynamo()
    create_need(
        client=db, table_name="mesa-operation-events", actor=human(),
        description="Reposición programada", quantity=2, unit="cajas",
        criticality="YELLOW", now=datetime(2026, 12, 6, 10, 0, tzinfo=timezone.utc),
    )
    state = db.transactions[0]["TransactItems"][0]["Put"]["Item"]
    assert "search_deadline_at" not in state
    assert "search_due_partition" not in state


def test_human_reprioritization_removes_deadline_index_for_non_red():
    db = RecordingDynamo()
    partition = "NEED#need-priority"
    db.items[(partition, "NEED_STATE")] = {
        "created_by": {"S": "human-1"},
        "owner_role": {"S": "merchant_owner"},
        "owner_organization_id": {"S": "merchant-1"},
        "need_status": {"S": "OPEN"},
        "criticality": {"S": "RED"},
    }
    db.items[(partition, "NEED_HEAD")] = {"head_hash": {"S": "previous-hash"}}
    change_criticality(
        client=db, table_name="mesa-operation-events", actor=human(),
        need_id="need-priority", criticality="YELLOW",
        now=datetime(2026, 12, 6, 10, 0, tzinfo=timezone.utc),
    )
    update = db.transactions[0]["TransactItems"][0]["Update"]
    assert update["UpdateExpression"].endswith("REMOVE search_deadline_at")
    assert update["ExpressionAttributeValues"][":due_partition"] == {"S": "NOT_RED"}
    assert ":search_deadline" not in update["ExpressionAttributeValues"]


def test_need_persists_human_declared_currency_and_unit_price_limit():
    db = RecordingDynamo()
    result = create_need(
        client=db, table_name="mesa-operation-events", actor=human(),
        description="Falta jamón", quantity=15, unit="kg", criticality="RED",
        currency="mxn", maximum_unit_price="125.50",
        now=datetime(2026, 12, 6, 10, 0, tzinfo=timezone.utc),
    )
    state = db.transactions[0]["TransactItems"][0]["Put"]["Item"]
    event = db.transactions[0]["TransactItems"][2]["Put"]["Item"]
    assert state["currency"] == {"S": "MXN"}
    assert state["maximum_unit_price"] == {"S": "125.50"}
    assert '"currency":"MXN"' in event["payload_json"]["S"]
    assert '"maximum_unit_price":"125.50"' in event["payload_json"]["S"]
    assert result["criticality"] == "RED"


@pytest.mark.parametrize("currency,limit", [
    (None, "100"),
    ("MXN", "0"),
    ("MXN", "-1"),
    ("MXN", "NaN"),
    ("MXN", "Infinity"),
    ("MX", "100"),
])
def test_invalid_need_purchase_constraints_are_rejected(currency, limit):
    db = RecordingDynamo()
    with pytest.raises(NeedError):
        create_need(
            client=db, table_name="mesa-operation-events", actor=human(),
            description="Falta jamón", quantity=15, unit="kg", criticality="RED",
            currency=currency, maximum_unit_price=limit,
        )
    assert db.transactions == []


def test_need_may_declare_currency_without_price_ceiling():
    db = RecordingDynamo()
    create_need(
        client=db, table_name="mesa-operation-events", actor=human(),
        description="Falta jamón", quantity=15, unit="kg", criticality="YELLOW",
        currency="MXN",
    )
    state = db.transactions[0]["TransactItems"][0]["Put"]["Item"]
    assert state["currency"] == {"S": "MXN"}
    assert "maximum_unit_price" not in state


def test_need_price_ceiling_rejects_json_number_to_avoid_float_rounding():
    db = RecordingDynamo()
    with pytest.raises(NeedError, match="decimal string"):
        create_need(
            client=db, table_name="mesa-operation-events", actor=human(),
            description="Falta jamón", quantity=15, unit="kg", criticality="RED",
            currency="MXN", maximum_unit_price=125.50,
        )
    assert db.transactions == []


def test_buyer_need_atomically_creates_linked_operation_for_existing_commerce_lifecycle():
    buyer = Actor(
        actor_id="buyer-1", role="buyer",
        verified_at=datetime(2026, 12, 9, tzinfo=timezone.utc),
        contact_reference="buyer", identity_provider="cognito",
    )
    db = RecordingDynamo()
    result = create_need(
        client=db, table_name="mesa", actor=buyer,
        description="20 cajas de papel", quantity=20, unit="cajas",
        criticality="ORANGE", currency="MXN",
        now=datetime(2026, 12, 9, 10, 0, tzinfo=timezone.utc),
    )
    assert result["operation_id"] == result["need_id"]
    assert result["operation_link_status"] == "CREATED_ATOMICALLY"
    assert result["coordination_lane"] == "EXPEDITED"
    assert len(db.transactions[0]["TransactItems"]) == 7
    puts = [item["Put"]["Item"] for item in db.transactions[0]["TransactItems"]]
    operation_state = next(item for item in puts if item["record_key"]["S"] == "STATE")
    assert operation_state["buyer_id"]["S"] == "buyer-1"
    assert operation_state["operation_status"]["S"] == "IN_RESEARCH"
    assert operation_state["need_id"]["S"] == result["need_id"]
    operation_events = [item for item in puts if item.get("event_type", {}).get("S") in {"REQUEST_CREATED", "RESEARCH_STARTED"}]
    assert len(operation_events) == 2
    assert operation_events[-1]["previous_event_hash"]["S"] == operation_events[0]["event_hash"]["S"]
    need_state = next(item for item in puts if item["record_key"]["S"] == "NEED_STATE")
    assert need_state["need_owner_actor_id"]["S"] == "buyer-1"
    assert need_state["linked_operation_id"]["S"] == result["operation_id"]


def test_merchant_owned_need_does_not_create_buyer_operation():
    db = RecordingDynamo()
    result = create_need(
        client=db, table_name="mesa", actor=human(),
        description="Falta jamón", quantity=15, unit="kg",
        criticality="YELLOW", currency="MXN",
        now=datetime(2026, 12, 9, 10, 0, tzinfo=timezone.utc),
    )
    assert result["operation_id"] is None
    assert result["operation_link_status"] == "NOT_LINKED"
    assert len(db.transactions[0]["TransactItems"]) == 3


def test_need_persists_preferences_as_declared_constraints():
    db = RecordingDynamo()
    create_need(
        client=db, table_name="mesa-operation-events", actor=human(),
        description="Find a shirt", quantity=1, unit="piece", criticality="YELLOW",
        preferences="black, size M", preference_mode="REQUIRED",
        now=datetime(2026, 12, 6, 10, 0, tzinfo=timezone.utc),
    )
    state = db.transactions[0]["TransactItems"][0]["Put"]["Item"]
    event = db.transactions[0]["TransactItems"][2]["Put"]["Item"]
    assert state["preferences"] == {"S": "black, size M"}
    assert state["preference_mode"] == {"S": "REQUIRED"}
    assert '"preferences":"black, size M"' in event["payload_json"]["S"]
    assert '"preference_mode":"REQUIRED"' in event["payload_json"]["S"]
