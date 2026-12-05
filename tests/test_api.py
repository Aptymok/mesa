from mesa.api import create_operation_endpoint, handler, process_pey_webhook


class NoCall:
    def __getattr__(self, name):
        raise AssertionError("Invalid signatures must be rejected before any external access.")


def test_health_endpoint_reports_incomplete_readiness():
    response = handler({"httpMethod": "GET", "path": "/health"}, None)
    assert response["statusCode"] == 200
    assert '"readiness":"incomplete"' in response["body"]
    assert '"production_payments_enabled":false' in response["body"]


def test_unknown_route_is_not_implemented():
    response = handler({"httpMethod": "POST", "path": "/payments"}, None)
    assert response["statusCode"] == 404


def test_invalid_webhook_signature_is_rejected_before_provider_or_database_calls():
    response = process_pey_webhook(
        {
            "body": '{"type":"codi.qr.payment_received"}',
            "isBase64Encoded": False,
            "headers": {},
        },
        dynamodb=NoCall(),
        pey=NoCall(),
        webhook_secret="whsec_dGVzdC1zZWNyZXQ=",
        table_name="mesa-operation-events",
    )
    assert response["statusCode"] == 401


class OperationDynamo:
    def __init__(self):
        self.transactions = []

    def transact_write_items(self, **kwargs):
        self.transactions.append(kwargs)


def participant_event(*, groups=None, body='{"item_query":"20 playeras","quantity":20,"currency":"MXN"}'):
    claims = {
        "sub": "buyer-123",
        "email": "buyer@example.test",
        "email_verified": "true",
        "auth_time": "1796493600",
    }
    if groups is not None:
        claims["cognito:groups"] = groups
        if "merchant_owners" in groups:
            claims["custom:merchant_id"] = "merchant-1"
    return {
        "requestContext": {"authorizer": {"claims": claims}},
        "body": body,
        "isBase64Encoded": False,
    }


def test_authenticated_buyer_can_create_operation_atomically():
    dynamodb = OperationDynamo()
    response = create_operation_endpoint(
        participant_event(),
        dynamodb=dynamodb,
        table_name="mesa-operation-events",
    )
    assert response["statusCode"] == 201
    assert len(dynamodb.transactions) == 1
    records = dynamodb.transactions[0]["TransactItems"]
    assert len(records) == 3
    state = next(item["Put"]["Item"] for item in records if item["Put"]["Item"]["record_key"]["S"] == "STATE")
    assert state["buyer_id"]["S"] == "buyer-123"
    assert state["request_item_query"]["S"] == "20 playeras"


def test_merchant_owner_cannot_create_buyer_operation():
    dynamodb = OperationDynamo()
    response = create_operation_endpoint(
        participant_event(groups=["merchant_owners"]),
        dynamodb=dynamodb,
        table_name="mesa-operation-events",
    )
    assert response["statusCode"] == 403
    assert dynamodb.transactions == []


def test_operation_creation_rejects_missing_authenticated_claims():
    dynamodb = OperationDynamo()
    response = create_operation_endpoint(
        {"body": '{"item_query":"x","quantity":1,"currency":"MXN"}'},
        dynamodb=dynamodb,
        table_name="mesa-operation-events",
    )
    assert response["statusCode"] == 401
    assert dynamodb.transactions == []


def test_operation_creation_rejects_malformed_json_without_database_write():
    dynamodb = OperationDynamo()
    response = create_operation_endpoint(
        participant_event(body="{bad json"),
        dynamodb=dynamodb,
        table_name="mesa-operation-events",
    )
    assert response["statusCode"] == 400
    assert dynamodb.transactions == []
