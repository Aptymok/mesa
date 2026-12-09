from __future__ import annotations

import json

from mesa import product_evidence_api as api


class MemoryDynamo:
    def __init__(self, items):
        self.items = items

    def get_item(self, **kwargs):
        key = (kwargs["Key"]["operation_id"]["S"], kwargs["Key"]["record_key"]["S"])
        return {"Item": self.items.get(key)}

    def put_item(self, **kwargs):
        item = kwargs["Item"]
        key = (item["operation_id"]["S"], item["record_key"]["S"])
        if key in self.items:
            raise RuntimeError("conditional conflict")
        self.items[key] = item

    def update_item(self, **kwargs):
        key = (kwargs["Key"]["operation_id"]["S"], kwargs["Key"]["record_key"]["S"])
        values = kwargs["ExpressionAttributeValues"]
        if ":yes" in values:
            self.items[key]["event_persisted"] = values[":yes"]
        if ":revoked" in values:
            self.items[key]["publication_status"] = values[":revoked"]


def event(actor_id):
    return {"requestContext": {"authorizer": {"claims": {
        "sub": actor_id, "email": actor_id + "@example.test",
        "email_verified": "true", "auth_time": "1796493600",
        "cognito:groups": ["buyers"],
    }}}}


def db_with_receipt():
    record = {"operation_id": "operation-1", "reference": "MESA-ABC123DEF456"}
    item = {
        "operation_id": {"S": "PUBLIC_EVIDENCE"},
        "record_key": {"S": "PUBLIC#MESA-ABC123DEF456"},
        "record_json": {"S": json.dumps(record)},
        "publication_status": {"S": "PUBLISHED"},
    }
    return MemoryDynamo({("PUBLIC_EVIDENCE", "PUBLIC#MESA-ABC123DEF456"): item})


def test_participant_revocation_hides_receipt_and_records_passport_event(monkeypatch):
    db = db_with_receipt()
    events = []
    monkeypatch.setattr(api, "build_operation_passport", lambda **kwargs: {
        "state": {"buyer_id": "buyer-1", "merchant_owner_actor_id": "merchant-1"}
    })
    monkeypatch.setattr(api, "append_operation_event", lambda **kwargs: events.append(kwargs))
    response = api.revoke_public_endpoint(
        event("buyer-1"), dynamodb=db, table_name="mesa", reference="MESA-ABC123DEF456"
    )
    assert response["statusCode"] == 200
    assert json.loads(response["body"])["publication_status"] == "REVOKED"
    assert events[0]["event_type"] == "PUBLIC_EVIDENCE_REVOKED"
    public = api.public_endpoint(
        {}, dynamodb=db, table_name="mesa", reference="MESA-ABC123DEF456"
    )
    assert public["statusCode"] == 404


def test_non_participant_cannot_revoke_public_receipt(monkeypatch):
    db = db_with_receipt()
    monkeypatch.setattr(api, "build_operation_passport", lambda **kwargs: {
        "state": {"buyer_id": "buyer-1", "merchant_owner_actor_id": "merchant-1"}
    })
    response = api.revoke_public_endpoint(
        event("outsider"), dynamodb=db, table_name="mesa", reference="MESA-ABC123DEF456"
    )
    assert response["statusCode"] == 403
    assert ("PUBLIC_EVIDENCE", "REVOKED#MESA-ABC123DEF456") not in db.items


def test_revocation_marker_suppresses_public_receipt_even_if_event_append_fails(monkeypatch):
    db = db_with_receipt()
    monkeypatch.setattr(api, "build_operation_passport", lambda **kwargs: {
        "state": {"buyer_id": "buyer-1", "merchant_owner_actor_id": "merchant-1"}
    })
    monkeypatch.setattr(api, "append_operation_event", lambda **kwargs: (_ for _ in ()).throw(RuntimeError("chain unavailable")))
    response = api.revoke_public_endpoint(
        event("buyer-1"), dynamodb=db, table_name="mesa", reference="MESA-ABC123DEF456"
    )
    assert response["statusCode"] == 202
    public = api.public_endpoint(
        {}, dynamodb=db, table_name="mesa", reference="MESA-ABC123DEF456"
    )
    assert public["statusCode"] == 404
