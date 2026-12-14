import json
from mesa.participant_workspace import profile_endpoint, merchant_sales_endpoint


def event(method="GET", subject="buyer-1", vendor=False, body=None):
    claims = {"sub": subject, "email": "verified@example.test", "email_verified": "true",
              "auth_time": "1796493600", "cognito:groups": ["merchant_owners"] if vendor else ["buyers"]}
    if vendor:
        claims["custom:merchant_id"] = "merchant-1"
    return {"httpMethod": method, "requestContext": {"authorizer": {"claims": claims}},
            "body": json.dumps(body or {})}


class ProfileDB:
    def __init__(self):
        self.items = {}
    def put_item(self, **kwargs):
        item = kwargs["Item"]
        self.items[item["operation_id"]["S"]] = item
    def get_item(self, **kwargs):
        return {"Item": self.items.get(kwargs["Key"]["operation_id"]["S"], {})}


def test_profile_is_private_and_age_is_derived():
    db = ProfileDB()
    result = profile_endpoint(event("PUT", body={"given_name": "Ana", "birth_date": "1990-01-01"}),
                              dynamodb=db, table_name="mesa")
    assert result["statusCode"] == 200
    data = json.loads(result["body"])
    assert data["profile"]["given_name"] == "Ana"
    assert data["age"] >= 36
    other = profile_endpoint(event(subject="buyer-2"), dynamodb=db, table_name="mesa")
    assert json.loads(other["body"])["profile"]["given_name"] == ""


def test_profile_rejects_role_injection_and_future_birth():
    db = ProfileDB()
    for body in ({"roles": ["merchant_owner"]}, {"birth_date": "2999-01-01"}):
        assert profile_endpoint(event("PUT", body=body), dynamodb=db, table_name="mesa")["statusCode"] == 400
    assert not db.items


def test_merchant_history_never_returns_other_merchant_offers():
    class DB:
        def scan(self, **kwargs):
            assert kwargs["ExpressionAttributeValues"][":owner"] == {"S": "vendor-1"}
            def offer(merchant, owner, op):
                return {k: {"S": v} for k, v in {"merchant_id": merchant, "merchant_owner_actor_id": owner,
                    "operation_id": op, "offer_id": "offer-1", "amount": "10", "currency": "MXN",
                    "description": "Item", "offer_status": "CONFIRMED_BY_MERCHANT"}.items()}
            return {"Items": [offer("merchant-1", "vendor-1", "owned"), offer("merchant-2", "vendor-2", "private")]}
        def get_item(self, **kwargs):
            assert kwargs["Key"]["operation_id"] == {"S": "owned"}
            return {"Item": {}}
    result = merchant_sales_endpoint(event(subject="vendor-1", vendor=True), dynamodb=DB(), table_name="mesa")
    data = json.loads(result["body"])
    assert result["statusCode"] == 200
    assert [r["operation_id"] for r in data["offers"]] == ["owned"]
    assert data["offers"][0]["payment_status"] == "NOT_LINKED"
    assert merchant_sales_endpoint(event(), dynamodb=DB(), table_name="mesa")["statusCode"] == 403
