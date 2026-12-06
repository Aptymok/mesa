from datetime import datetime, timezone

from mesa.needs_scheduler import mark_expired_searches


class SchedulerDynamo:
    def __init__(self, items):
        self.items = items
        self.transactions = []
        self.query_requests = []

    def query(self, **kwargs):
        self.query_requests.append(kwargs)
        return {"Items": self.items}

    def get_item(self, *, TableName, Key, ConsistentRead):
        key = (Key["operation_id"]["S"], Key["record_key"]["S"])
        return {"Item": {
            "head_hash": {"S": "prior-hash"}
        } if key[1] == "NEED_HEAD" else None}

    def transact_write_items(self, **kwargs):
        self.transactions.append(kwargs)


def due_need():
    return {
        "operation_id": {"S": "NEED#need-urgent"},
        "record_key": {"S": "NEED_STATE"},
        "need_id": {"S": "need-urgent"},
        "criticality": {"S": "RED"},
        "search_status": {"S": "IN_PROGRESS"},
        "search_due_partition": {"S": "RED_ACTIVE"},
        "search_deadline_at": {"S": "2026-12-06T10:10:00+00:00"},
    }


def test_scheduler_marks_due_red_search_and_appends_derived_event():
    db = SchedulerDynamo([due_need()])
    result = mark_expired_searches(
        client=db,
        table_name="mesa-operation-events",
        now=datetime(2026, 12, 6, 10, 11, tzinfo=timezone.utc),
    )
    assert result == {"marked_expired": 1, "skipped_stale": 0}
    assert db.query_requests[0]["IndexName"] == "NeedSearchDeadlineIndex"
    assert db.query_requests[0]["ExpressionAttributeValues"][":active"] == {"S": "RED_ACTIVE"}
    assert len(db.transactions) == 1
    actions = db.transactions[0]["TransactItems"]
    assert len(actions) == 3
    update = actions[0]["Update"]
    assert update["ExpressionAttributeValues"][":expired"] == {"S": "EXPIRED"}
    assert update["ExpressionAttributeValues"][":expired_partition"] == {"S": "RED_EXPIRED"}
    event = actions[2]["Put"]["Item"]
    assert event["event_type"] == {"S": "NEED_SEARCH_DEADLINE_EXPIRED"}
    assert event["epistemic_status"] == {"S": "DERIVED"}
    assert event["actor_id"] == {"S": "mesa-system:deadline-monitor"}


def test_scheduler_does_not_duplicate_a_concurrent_human_transition():
    class TransactionCanceledException(Exception):
        pass

    class StaleDynamo(SchedulerDynamo):
        class exceptions:
            TransactionCanceledException = TransactionCanceledException

        def transact_write_items(self, **kwargs):
            raise self.exceptions.TransactionCanceledException()

    db = StaleDynamo([due_need()])
    result = mark_expired_searches(
        client=db,
        table_name="mesa-operation-events",
        now=datetime(2026, 12, 6, 10, 11, tzinfo=timezone.utc),
    )
    assert result == {"marked_expired": 0, "skipped_stale": 1}
