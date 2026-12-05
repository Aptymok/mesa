from mesa.api import handler, process_pey_webhook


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
