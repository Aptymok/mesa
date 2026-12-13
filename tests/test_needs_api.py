import json

import mesa.needs_api as api


def buyer_event(need_id=None):
    event = {
        "requestContext": {"authorizer": {"claims": {
            "sub": "buyer-1", "email": "buyer@example.test",
            "email_verified": "true", "auth_time": "1796493600",
            "cognito:groups": ["buyers"],
        }}},
        "body": "{}",
    }
    if need_id:
        event["pathParameters"] = {"needId": need_id}
    return event


def test_list_needs_queries_only_authenticated_actor_partition():
    class DB:
        def query(self, **kwargs):
            assert kwargs["IndexName"] == "NeedOwnerIndex"
            assert kwargs["ExpressionAttributeValues"][":owner"] == {"S": "buyer-1"}
            return {"Items": [{
                "need_id": {"S": "need-1"}, "description": {"S": "Paper"},
                "criticality": {"S": "RED"}, "need_status": {"S": "OPEN"},
                "created_by": {"S": "buyer-1"},
                "preferences": {"S": "black, size M"},
                "preference_mode": {"S": "REQUIRED"},
            }]}
    response = api.list_needs_endpoint(buyer_event(), dynamodb=DB(), table_name="mesa")
    body = json.loads(response["body"])
    assert response["statusCode"] == 200
    assert body["needs"][0]["need_id"] == "need-1"
    assert body["needs"][0]["preferences"] == "black, size M"
    assert body["needs"][0]["preference_mode"] == "REQUIRED"


def test_list_needs_rejects_missing_identity_before_database_access():
    class NoDB:
        def query(self, **kwargs):
            raise AssertionError("Unauthenticated request must not query needs.")
    response = api.list_needs_endpoint({"body": "{}"}, dynamodb=NoDB(), table_name="mesa")
    assert response["statusCode"] == 401


def test_coordinate_endpoint_passes_authenticated_actor_and_need(monkeypatch):
    observed = {}
    def coordinate(**kwargs):
        observed.update(kwargs)
        return {"need_id": kwargs["need_id"], "run_status": "COMPLETED",
                "supplier_search_performed": False}
    monkeypatch.setattr(api, "coordinate_need", coordinate)
    response = api.coordinate_need_endpoint(
        buyer_event("need-1"), dynamodb=object(), secrets_client=object(),
        table_name="mesa", model_gateway_secret_arn="secret-arn",
    )
    assert response["statusCode"] == 200
    assert observed["need_id"] == "need-1"
    assert observed["actor"].actor_id == "buyer-1"


def test_coordinate_endpoint_rejects_missing_authentication_before_runtime(monkeypatch):
    monkeypatch.setattr(api, "coordinate_need", lambda **kwargs: (_ for _ in ()).throw(
        AssertionError("Unauthenticated request must not invoke runtime.")))
    response = api.coordinate_need_endpoint(
        {"pathParameters": {"needId": "need-1"}}, dynamodb=object(),
        secrets_client=object(), table_name="mesa", model_gateway_secret_arn="secret",
    )
    assert response["statusCode"] == 401


def test_need_passport_reconstructs_verified_chain_for_owner():
    from datetime import datetime, timezone
    from mesa.contracts import EpistemicStatus, OperationEvent
    from mesa.event_log import calculate_event_hash
    need_id = "need-passport-1"
    partition = "NEED#" + need_id
    event = OperationEvent(
        operation_id=partition, event_type="NEED_CREATED",
        epistemic_status=EpistemicStatus.DECLARED, actor_id="buyer-1",
        source_reference="cognito:sub",
        occurred_at=datetime(2026, 12, 9, tzinfo=timezone.utc),
        payload={"description": "Paper", "criticality": "YELLOW"},
    )
    digest = calculate_event_hash(event, None)
    event_item = {
        "operation_id": {"S": partition}, "record_key": {"S": "EVENT#" + event.event_id},
        "event_id": {"S": event.event_id}, "event_type": {"S": event.event_type},
        "epistemic_status": {"S": "DECLARED"}, "actor_id": {"S": "buyer-1"},
        "source_reference": {"S": "cognito:sub"}, "occurred_at": {"S": event.occurred_at.isoformat()},
        "payload_json": {"S": json.dumps(event.payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)}, "previous_event_hash": {"S": ""},
        "event_hash": {"S": digest},
    }
    state = {
        "need_id": {"S": need_id}, "created_by": {"S": "buyer-1"},
        "owner_role": {"S": "buyer"}, "owner_organization_id": {"S": ""},
        "description": {"S": "Paper"}, "quantity": {"N": "3"}, "unit": {"S": "boxes"},
        "criticality": {"S": "YELLOW"}, "coordination_lane": {"S": "SCHEDULED"},
        "need_status": {"S": "OPEN"}, "search_status": {"S": "IN_PROGRESS"},
        "preferences": {"S": "black, size M"}, "preference_mode": {"S": "REQUIRED"},
    }
    class DB:
        def get_item(self, **kwargs):
            key = kwargs["Key"]["record_key"]["S"]
            return {"Item": state if key == "NEED_STATE" else {
                "head_hash": {"S": digest}, "last_event_id": {"S": event.event_id}
            }}
        def query(self, **kwargs):
            return {"Items": [event_item, {
                "operation_id": {"S": partition}, "record_key": {"S": "AGENT_RUN#run-1"},
                "run_id": {"S": "run-1"}, "status": {"S": "COMPLETED"},
            }]}
    response = api.get_need_passport_endpoint(
        buyer_event(need_id), dynamodb=DB(), table_name="mesa"
    )
    body = json.loads(response["body"])
    assert response["statusCode"] == 200
    assert body["chain_status"] == "VALID"
    assert body["events"][0]["event_type"] == "NEED_CREATED"
    assert body["agent_runs"][0]["run_id"] == "run-1"
    assert body["need"]["preferences"] == "black, size M"
    assert body["need"]["preference_mode"] == "REQUIRED"


def test_need_passport_denies_another_authenticated_participant():
    from datetime import datetime, timezone
    state = {
        "created_by": {"S": "another-buyer"}, "owner_role": {"S": "buyer"},
        "owner_organization_id": {"S": ""},
    }
    class DB:
        def get_item(self, **kwargs):
            return {"Item": state if kwargs["Key"]["record_key"]["S"] == "NEED_STATE" else {
                "head_hash": {"S": "hash"}, "last_event_id": {"S": "event"}
            }}
        def query(self, **kwargs):
            raise AssertionError("Non-owner must be denied before querying history.")
    response = api.get_need_passport_endpoint(
        buyer_event("need-private"), dynamodb=DB(), table_name="mesa"
    )
    assert response["statusCode"] == 403
