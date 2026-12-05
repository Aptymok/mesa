from datetime import datetime, timezone

import pytest

from mesa.operation_creation import (
    OperationCreationConflict,
    OperationInputError,
    create_buyer_operation,
)


class FakeDynamo:
    def __init__(self, fail=False):
        self.calls = []
        self.fail = fail

    def transact_write_items(self, **kwargs):
        self.calls.append(kwargs)
        if self.fail:
            raise RuntimeError("transaction rejected")


def test_operation_creation_atomically_writes_state_head_and_initial_event():
    client = FakeDynamo()
    result = create_buyer_operation(
        client=client,
        table_name="mesa-operation-events",
        buyer_id="buyer-123",
        request={"item_query": "quesadillas", "quantity": 4, "currency": "mxn"},
        operation_id="op-test",
        now=datetime(2026, 12, 5, tzinfo=timezone.utc),
    )
    writes = client.calls[0]["TransactItems"]
    assert result["operation_id"] == "op-test"
    assert result["status"] == "REQUESTED"
    assert result["epistemic_status"] == "DECLARED"
    assert len(writes) == 3
    assert {entry["Put"]["Item"]["record_key"]["S"].split("#")[0] for entry in writes} == {
        "STATE", "HEAD", "EVENT"
    }
    event = next(entry["Put"]["Item"] for entry in writes if entry["Put"]["Item"]["record_key"]["S"].startswith("EVENT#"))
    head = next(entry["Put"]["Item"] for entry in writes if entry["Put"]["Item"]["record_key"]["S"] == "HEAD")
    assert event["event_hash"]["S"] == head["head_hash"]["S"]
    assert event["epistemic_status"]["S"] == "DECLARED"


@pytest.mark.parametrize("payload", [
    {"item_query": "", "quantity": 1, "currency": "MXN"},
    {"item_query": "quesadillas", "quantity": True, "currency": "MXN"},
    {"item_query": "quesadillas", "quantity": 0, "currency": "MXN"},
    {"item_query": "quesadillas", "quantity": 1, "currency": "MX"},
])
def test_invalid_buyer_requests_are_rejected_without_database_write(payload):
    client = FakeDynamo()
    with pytest.raises(OperationInputError):
        create_buyer_operation(
            client=client, table_name="table", buyer_id="buyer", request=request
        )
    assert client.calls == []


def test_failed_transaction_is_not_reported_as_created():
    client = FakeDynamo(fail=True)
    with pytest.raises(OperationCreationConflict):
        create_buyer_operation(
            client=client, table_name="table", buyer_id="buyer",
            request={"item_query": "quesadillas", "quantity": 1, "currency": "MXN"}
        )
