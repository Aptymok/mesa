from mesa.api import handler


def test_health_endpoint_reports_incomplete_readiness():
    response = handler({"httpMethod": "GET", "path": "/health"}, None)
    assert response["statusCode"] == 200
    assert '"readiness": "incomplete"' in response["body"]
    assert '"production_payments_enabled": false' in response["body"]


def test_unknown_route_is_not_implemented():
    response = handler({"httpMethod": "POST", "path": "/payments"}, None)
    assert response["statusCode"] == 404
