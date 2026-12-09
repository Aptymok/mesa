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
            }]}
    response = api.list_needs_endpoint(buyer_event(), dynamodb=DB(), table_name="mesa")
    body = json.loads(response["body"])
    assert response["statusCode"] == 200
    assert body["needs"][0]["need_id"] == "need-1"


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
