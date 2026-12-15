from mesa.api import create_operation_endpoint, handler, process_pey_webhook


class NoCall:
    def __getattr__(self, name):
        raise AssertionError("Invalid signatures must be rejected before any external access.")


def test_health_reports_account_scoped_availability_without_asserting_payment_readiness():
    response = handler({"httpMethod": "GET", "path": "/health"}, None)
    assert response["statusCode"] == 200
    import json
    data = json.loads(response["body"])
    assert data["readiness"] == "account_scoped"
    assert data["payment_availability"] == "ACCOUNT_VERIFICATION_REQUIRED"
    assert data["production_payments_enabled"] is None
    assert data["public_receipts"] == "AUTHORIZED_PUBLICATION_ONLY"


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


class CatalogDynamo:
    def get_item(self, **kwargs):
        return {
            "Item": {
                "buyer_id": {"S": "buyer-123"},
                "request_item_query": {"S": "20 playeras"},
                "request_quantity": {"N": "20"},
                "request_currency": {"S": "MXN"},
            }
        }

    def query(self, **kwargs):
        assert kwargs["ExpressionAttributeValues"][":connector_partition"] == {"S": "CONNECTOR#buyer-123"}
        return {"Items": [{
            "connector_type": {"S": "MERCHANT_STORE"},
            "merchant_id": {"S": "merchant-1"},
            "platform": {"S": "shopify"},
            "record_key": {"S": "STORE#connector-1"},
            "secret_reference": {"S": "secretsmanager:mesa/merchants/merchant-1/store-connection"},
            "status": {"S": "PENDING_CREDENTIAL_VERIFICATION"},
            "scopes_json": {"S": '["catalog.read"]'},
        }]}


class CatalogSecrets:
    def __init__(self, value):
        self.value = value
        self.requested_secret = None

    def get_secret_value(self, **kwargs):
        self.requested_secret = kwargs["SecretId"]
        return {"SecretString": self.value}


def merchant_event():
    event = participant_event(groups=["merchant_owners"])
    event["pathParameters"] = {"operationId": "operation-123"}
    return event


def test_catalog_assessment_rejects_non_merchant_before_secret_or_store_access():
    from mesa.api import create_catalog_assessment_endpoint

    secrets = NoCall()
    response = create_catalog_assessment_endpoint(
        participant_event(groups=["buyers"]),
        dynamodb=NoCall(),
        secrets_client=secrets,
        table_name="mesa-operation-events",
    )
    assert response["statusCode"] == 403


def test_catalog_assessment_uses_authenticated_merchant_secret_and_never_authorizes_payment(monkeypatch):
    import json
    from types import SimpleNamespace
    import mesa.adapters.shopify as shopify
    import mesa.catalog_workflow as workflow
    from mesa.api import create_catalog_assessment_endpoint

    secrets = CatalogSecrets(json.dumps({
        "provider": "shopify",
        "shop_domain": "merchant-one.myshopify.com",
        "access_token": "test-token",
    }))
    observed = {}

    class ShopifyClient:
        def __init__(self, *, shop_domain, access_token):
            observed["shop_domain"] = shop_domain
            observed["access_token"] = access_token

    def run_assessment(**kwargs):
        observed["initiated_by"] = kwargs["initiated_by"]
        observed["merchant_id"] = kwargs["merchant_id"]
        observed["request"] = kwargs["request"]
        return SimpleNamespace(
            operation_id="operation-123",
            workflow_run_id="run-123",
            status="OWNER_CONFIRMATION_REQUIRED",
            selected_source_reference="shopify:variant:1",
            evaluations=(),
            executions=(),
            handoffs=(),
            event_hashes=("event-hash",),
            epistemic_status="DERIVED",
        )

    monkeypatch.setattr(shopify, "ShopifyAdminClient", ShopifyClient)
    monkeypatch.setattr(workflow, "run_catalog_assessment", run_assessment)
    monkeypatch.setattr(
        "mesa.api.build_operation_passport",
        lambda **kwargs: {"event_chain_status": "VALID"},
    )
    response = create_catalog_assessment_endpoint(
        merchant_event(),
        dynamodb=CatalogDynamo(),
        secrets_client=secrets,
        table_name="mesa-operation-events",
    )
    body = json.loads(response["body"])
    assert response["statusCode"] == 200
    assert secrets.requested_secret == "mesa/merchants/merchant-1/store-connection"
    assert observed["shop_domain"] == "merchant-one.myshopify.com"
    assert observed["initiated_by"] == "buyer-123"
    assert observed["merchant_id"] == "merchant-1"
    assert body["merchant_confirmation_required"] is True
    assert body["offer_created"] is False
    assert body["inventory_reserved"] is False
    assert body["payment_authorized"] is False


def test_agent_run_endpoint_rejects_unrelated_actor_before_secret_access():
    from mesa.api import run_operation_agents_endpoint
    class OperationDB:
        def get_item(self, **kwargs):
            return {"Item": {"buyer_id": {"S": "buyer-123"}}}
    response = run_operation_agents_endpoint(
        {"requestContext": {"authorizer": {"claims": {
            "sub": "intruder", "email": "intruder@example.test", "email_verified": "true",
            "auth_time": "1796493600", "cognito:groups": ["buyers"],
        }}}, "pathParameters": {"operationId": "op-1"}},
        dynamodb=OperationDB(), secrets_client=NoCall(), table_name="mesa",
        model_gateway_secret_arn="secret-arn",
    )
    assert response["statusCode"] == 403


def test_agent_run_endpoint_injects_gateway_secret_and_persists_provenance(monkeypatch):
    import json
    from types import SimpleNamespace
    import mesa.api as api

    class DB:
        def get_item(self, **kwargs):
            return {"Item": {"buyer_id": {"S": "buyer-123"}}}

    class Secrets:
        def get_secret_value(self, **kwargs):
            assert kwargs["SecretId"] == "secret-arn"
            return {"SecretString": json.dumps({
                "endpoint": "https://gateway.example.test/v1",
                "model": "model-test", "api_key": "secret-test",
            })}

    captured = {}
    class Gateway:
        def __init__(self, **kwargs):
            captured["gateway"] = kwargs

    class Runtime:
        def __init__(self, **kwargs):
            captured["runtime_init"] = kwargs

        def run(self, **kwargs):
            captured["run"] = kwargs
            return SimpleNamespace(
                run_id="run-1", status="COMPLETED", executions=(), handoffs=(),
                final_output={"summary": "analyzed"}, blockers=(),
            )

    monkeypatch.setattr(api, "build_operation_passport", lambda **kwargs: {"event_chain_status": "VALID"})
    monkeypatch.setattr(api, "OpenAICompatibleGateway", Gateway)
    monkeypatch.setattr(api, "AgentRuntime", Runtime)
    monkeypatch.setattr(api, "persist_agent_run", lambda **kwargs: "event-hash")
    response = api.run_operation_agents_endpoint(
        participant_event(groups=["buyers"]) | {"pathParameters": {"operationId": "op-1"}},
        dynamodb=DB(), secrets_client=Secrets(), table_name="mesa",
        model_gateway_secret_arn="secret-arn",
    )
    body = json.loads(response["body"])
    assert response["statusCode"] == 200
    assert captured["gateway"]["api_key"] == "secret-test"
    assert captured["runtime_init"] == {"max_handoffs": 2, "max_attempts": 1}
    assert captured["run"]["initial_agent"] == "coordinator"
    assert body["event_hash"] == "event-hash"
    assert body["authority_granted"] is False
    assert body["payment_authorized"] is False


def test_fulfillment_completion_requires_buyer_and_buyer_evidence(monkeypatch):
    import json
    import mesa.api as api
    observed = {}
    class Executor:
        def __init__(self, **kwargs): observed["table_name"] = kwargs["table_name"]
        def confirm_buyer_delivery(self, **kwargs):
            observed["confirmation"] = kwargs
            return {"verification_status": "VERIFIED"}
        def complete_operation(self, **kwargs):
            observed["completion"] = kwargs
            return {"operation_status": "COMPLETED", "event_hash": "completion-hash"}
    monkeypatch.setattr(api, "FulfillmentExecutor", Executor)
    event = participant_event(groups=["buyers"])
    event["pathParameters"] = {"operationId": "op-1", "fulfillmentId": "ful-1"}
    event["body"] = json.dumps({"evidence_reference": "evidence-1"})
    response = api.confirm_operation_fulfillment_endpoint(event, dynamodb=object(), table_name="mesa")
    body = json.loads(response["body"])
    assert response["statusCode"] == 200
    assert body["operation_status"] == "COMPLETED"
    assert observed["confirmation"]["evidence_reference"] == "evidence-1"
    assert observed["completion"]["fulfillment_id"] == "ful-1"

def test_fulfillment_completion_rejects_merchant_owner(monkeypatch):
    import mesa.api as api
    class NoInstantiate:
        def __init__(self, **kwargs):
            raise AssertionError("Non-buyers must be rejected before fulfillment access.")
    monkeypatch.setattr(api, "FulfillmentExecutor", NoInstantiate)
    event = participant_event(groups=["merchant_owners"])
    event["pathParameters"] = {"operationId": "op-1", "fulfillmentId": "ful-1"}
    response = api.confirm_operation_fulfillment_endpoint(event, dynamodb=object(), table_name="mesa")
    assert response["statusCode"] == 403


def test_connector_discovery_is_metadata_only(monkeypatch):
    import json
    import mesa.api as api
    from types import SimpleNamespace
    monkeypatch.setattr(api, "discover_connector_url", lambda url: SimpleNamespace(
        normalized_url="https://shop.myshopify.com", host="shop.myshopify.com",
        provider_hint="shopify", required_setup=("merchant_owner_consent", "catalog.read"),
        discovery_status="METADATA_ONLY",
    ))
    event = participant_event(groups=["buyers"])
    event["body"] = json.dumps({"url": "https://shop.myshopify.com"})
    response = api.discover_connector_endpoint(event)
    body = json.loads(response["body"])
    assert response["statusCode"] == 200
    assert body["connection_created"] is False
    assert body["credentials_accessed"] is False

def test_mcp_registration_requires_explicit_consent_and_records_pending_state(monkeypatch):
    import json
    import mesa.api as api
    observed = {}
    class Hub:
        def __init__(self, **kwargs): observed["table_name"] = kwargs["table_name"]
        def register_mcp_server(self, **kwargs):
            observed.update(kwargs)
            if not kwargs["human_consent_confirmed"]:
                raise api.ConnectorError("consent required")
            return {"connector_id": "connector-1", "status": "PENDING_VERIFICATION",
                    "server_url": kwargs["server_url"], "epistemic_status": "DECLARED"}
    monkeypatch.setattr(api, "ConnectorHub", Hub)
    event = participant_event(groups=["buyers"])
    event["body"] = json.dumps({
        "server_name": "supplier-mcp", "server_url": "https://mcp.example.test",
        "scopes": ["catalog.read"], "human_consent_confirmed": True,
    })
    response = api.register_mcp_server_endpoint(event, dynamodb=object(), table_name="mesa")
    body = json.loads(response["body"])
    assert response["statusCode"] == 201
    assert body["protocol_handshake"] == "NOT_PERFORMED"
    assert body["tool_execution_authorized"] is False
    assert observed["owner_id"] == "buyer-123"


def test_store_connector_endpoint_requires_merchant_owner_and_never_grants_writes(monkeypatch):
    import json
    import mesa.api as api
    observed = {}
    class Hub:
        def __init__(self, **kwargs):
            observed["table_name"] = kwargs["table_name"]
        def register_store_connector(self, **kwargs):
            observed.update(kwargs)
            return {
                "connector_id": "store-1", "merchant_id": kwargs["merchant_id"],
                "platform": "shopify", "status": "PENDING_CREDENTIAL_VERIFICATION",
                "write_execution_authorized": False,
            }
    monkeypatch.setattr(api, "ConnectorHub", Hub)
    event = participant_event(groups=["merchant_owners"])
    event["body"] = json.dumps({
        "store_url": "https://merchant-one.myshopify.com",
        "scopes": ["catalog.read", "orders.create"],
        "human_consent_confirmed": True,
    })
    response = api.register_store_connector_endpoint(event, dynamodb=object(), table_name="mesa")
    body = json.loads(response["body"])
    assert response["statusCode"] == 201
    assert observed["merchant_id"] == "merchant-1"
    assert observed["secret_reference"] == "secretsmanager:mesa/merchants/merchant-1/store-connection"
    assert body["write_execution_authorized"] is False


def test_store_connector_endpoint_rejects_buyer_before_registry_access(monkeypatch):
    import mesa.api as api
    class NoInstantiate:
        def __init__(self, **kwargs):
            raise AssertionError("Buyers cannot register merchant store connectors.")
    monkeypatch.setattr(api, "ConnectorHub", NoInstantiate)
    response = api.register_store_connector_endpoint(
        participant_event(groups=["buyers"]), dynamodb=object(), table_name="mesa"
    )
    assert response["statusCode"] == 403


def test_catalog_assessment_requires_registered_store_before_secret_access(monkeypatch):
    import json
    import mesa.api as api
    class UnregisteredStoreDB(CatalogDynamo):
        def query(self, **kwargs): return {"Items": []}
    secrets = NoCall()
    monkeypatch.setattr(api, "build_operation_passport", lambda **kwargs: {"event_chain_status": "VALID"})
    response = api.create_catalog_assessment_endpoint(
        merchant_event(), dynamodb=UnregisteredStoreDB(),
        secrets_client=secrets, table_name="mesa",
    )
    assert response["statusCode"] == 409
    assert json.loads(response["body"])["error"] == "merchant_store_registration_required"


def test_api_responses_include_cors_headers_for_browser_clients():
    from mesa.api import _response
    response = _response(200, {"status": "ok"})
    assert response["headers"]["access-control-allow-origin"] == "https://mesa-zeta-six.vercel.app"
    assert response["headers"]["vary"] == "Origin"
    assert response["headers"]["cache-control"] == "no-store"


def test_save_connection_credentials_persists_secret_and_never_returns_plaintext():
    import json
    import mesa.api as api

    class Secrets:
        def __init__(self): self.saved = None
        def create_secret(self, **kwargs):
            self.saved = kwargs
            return {"ARN": "arn:aws:secretsmanager:us-east-1:123456789012:secret:mesa/merchants/merchant-1/shopify/primary"}

    class DB:
        def __init__(self): self.item = None
        def put_item(self, **kwargs): self.item = kwargs["Item"]

    event = participant_event(
        groups=["merchant_owners"],
        body=json.dumps({
            "provider": "shopify", "connection_id": "primary",
            "store_url": "https://example.myshopify.com",
            "credentials": {"access_token": "sensitive-token"},
            "human_consent_confirmed": True,
        }),
    )
    secrets, db = Secrets(), DB()
    monkeypatch_discovery = api.discover_connector_url
    api.discover_connector_url = lambda url: type("Discovery", (), {"provider_hint": "shopify", "host": "example.myshopify.com", "normalized_url": "https://example.myshopify.com"})()
    try:
        response = api.save_connection_credentials_endpoint(
            event, dynamodb=db, secrets_client=secrets, table_name="mesa",
        )
    finally:
        api.discover_connector_url = monkeypatch_discovery
    body = json.loads(response["body"])
    assert response["statusCode"] == 201
    assert secrets.saved["SecretString"] == '{"provider":"shopify","shop_domain":"example.myshopify.com","access_token":"sensitive-token"}'
    assert "sensitive-token" not in response["body"]
    assert body["secret_returned"] is False
    assert body["connection_status"] == "PENDING_VERIFICATION"
    assert db.item["secret_reference"]["S"] == body["secret_reference"]


def test_save_connection_credentials_rejects_missing_human_consent_before_secret_write():
    import mesa.api as api
    class NoSecrets:
        def create_secret(self, **kwargs):
            raise AssertionError("No secret may be written without explicit human consent.")
    response = api.save_connection_credentials_endpoint(
        participant_event(groups=["merchant_owners"], body='{"provider":"pey","credentials":{"api_key":"x"}}'),
        dynamodb=NoCall(), secrets_client=NoSecrets(), table_name="mesa",
    )
    assert response["statusCode"] == 400
    assert "explicit_human_consent_required" in response["body"]


def test_save_connection_credentials_rejects_non_merchant_before_secret_write():
    import mesa.api as api
    class NoSecrets:
        def create_secret(self, **kwargs):
            raise AssertionError("Buyers cannot store merchant integration credentials.")
    response = api.save_connection_credentials_endpoint(
        participant_event(groups=["buyers"], body='{"provider":"pey","credentials":{"api_key":"x"},"human_consent_confirmed":true}'),
        dynamodb=NoCall(), secrets_client=NoSecrets(), table_name="mesa",
    )
    assert response["statusCode"] == 403


def test_list_connections_returns_only_safe_metadata_for_authenticated_merchant_owner():
    import json
    import mesa.api as api
    class DB:
        def query(self, **kwargs):
            assert kwargs["ExpressionAttributeValues"][":partition"] == {"S": "CONNECTOR#buyer-123"}
            return {"Items": [{
                "record_key": {"S": "CONNECTION#shopify#primary"},
                "provider": {"S": "shopify"}, "connection_id": {"S": "primary"},
                "connection_status": {"S": "PENDING_VERIFICATION"},
                "secret_reference": {"S": "arn:aws:secretsmanager:region:account:secret:mesa/merchants/merchant-1/shopify/primary"},
                "created_at": {"S": "2026-12-09T00:00:00+00:00"},
                "api_key": {"S": "must-not-be-returned"},
            }]}
    response = api.list_connections_endpoint(
        participant_event(groups=["merchant_owners"]), dynamodb=DB(), table_name="mesa",
    )
    body = json.loads(response["body"])
    assert response["statusCode"] == 200
    assert body["connections"][0]["connection_status"] == "PENDING_VERIFICATION"
    assert "must-not-be-returned" not in response["body"]
    assert "api_key" not in response["body"]


def test_operation_passport_denies_nonparticipant_before_reconstruction(monkeypatch):
    import mesa.api as api
    class DB:
        def get_item(self, **kwargs):
            return {"Item": {
                "buyer_id": {"S": "different-buyer"},
                "merchant_id": {"S": "merchant-1"},
                "merchant_owner_actor_id": {"S": "merchant-owner-1"},
            }}
        def query(self, **kwargs):
            raise AssertionError("Unauthorized access must not enumerate operation records.")
    monkeypatch.setattr(api, "build_operation_passport", lambda **kwargs: (_ for _ in ()).throw(
        AssertionError("Unauthorized users must not reconstruct the passport.")
    ))
    event = participant_event(groups=["buyers"])
    event["pathParameters"] = {"operationId": "private-operation"}
    response = api.get_operation_passport(event, dynamodb=DB(), table_name="mesa")
    assert response["statusCode"] == 403


def test_agent_passport_trace_redacts_secrets_and_contact_values():
    import json
    from mesa.reality_controls import sanitize_trace
    trace = sanitize_trace({
        "agent_id": "offer_evaluator",
        "prompt_snapshot": "Use api_key=super-secret to inspect",
        "serialized_context": "{\"access_token\":\"json-secret-value\"}",
        "tools": [{"name": "shopify", "arguments": {"access_token": "token-value"}}],
        "response_snapshot": "contact buyer@example.test",
    })
    serialized = json.dumps(trace)
    assert "super-secret" not in serialized
    assert "token-value" not in serialized
    assert "json-secret-value" not in serialized
    assert "buyer@example.test" not in serialized
    assert "[REDACTED]" in serialized


def test_merchant_owner_can_revoke_own_connection_and_status_is_persisted():
    import json
    import mesa.api as api
    class DB:
        def __init__(self): self.updates = []
        def get_item(self, **kwargs):
            return {"Item": {
                "owner_actor_id": {"S": "buyer-123"},
                "connection_status": {"S": "PENDING_VERIFICATION"},
            }}
        def update_item(self, **kwargs): self.updates.append(kwargs)
    db = DB()
    event = participant_event(
        groups=["merchant_owners"],
        body=json.dumps({"provider": "pey", "connection_id": "primary"}),
    )
    response = api.revoke_connection_endpoint(event, dynamodb=db, table_name="mesa")
    assert response["statusCode"] == 200
    assert len(db.updates) == 1
    assert db.updates[0]["ExpressionAttributeValues"][":revoked"] == {"S": "REVOKED"}


def test_connection_revocation_rejects_non_owner_before_database_access():
    import mesa.api as api
    response = api.revoke_connection_endpoint(
        participant_event(groups=["buyers"], body='{"provider":"pey","connection_id":"primary"}'),
        dynamodb=NoCall(), table_name="mesa",
    )
    assert response["statusCode"] == 403


def test_merchant_pey_connection_verification_requires_provider_readback(monkeypatch):
    import json
    from types import SimpleNamespace
    import mesa.api as api
    class DB:
        def __init__(self): self.updates = []
        def get_item(self, **kwargs):
            return {"Item": {
                "owner_actor_id": {"S": "buyer-123"},
                "secret_reference": {"S": "arn:aws:secretsmanager:region:account:secret:mesa/merchant/pey"},
                "connection_status": {"S": "PENDING_VERIFICATION"},
            }}
        def update_item(self, **kwargs): self.updates.append(kwargs)
    class Secrets:
        def get_secret_value(self, **kwargs):
            return {"SecretString": json.dumps({
                "api_key": "secret-key", "bank_account_id": "pey-account-1",
                "declared_legal_name": "Comercial Uno",
            })}
    class Pey:
        def __init__(self, api_key): assert api_key == "secret-key"
        def get_bank_account(self, account_id):
            assert account_id == "pey-account-1"
            return SimpleNamespace(
                bank_account_id=account_id, account_holder_name="Comercial Uno",
                codi_status="ACTIVE",
            )
    monkeypatch.setattr(api, "PeyClient", Pey)
    db = DB()
    response = api.verify_merchant_pey_connection_endpoint(
        participant_event(groups=["merchant_owners"], body='{"provider":"pey","connection_id":"primary"}'),
        dynamodb=db, secrets_client=Secrets(), table_name="mesa",
    )
    body = json.loads(response["body"])
    assert response["statusCode"] == 200
    assert body["connection_status"] == "CONNECTED"
    assert body["codi_status"] == "ACTIVE"
    assert "secret-key" not in response["body"]
    assert db.updates[0]["ExpressionAttributeValues"][":connected"] == {"S": "CONNECTED"}


def test_store_and_pey_connections_require_primary_binding_until_multi_store_support_exists():
    import mesa.api as api
    response = api.save_connection_credentials_endpoint(
        participant_event(
            groups=["merchant_owners"],
            body='{"provider":"pey","connection_id":"secondary","credentials":{"api_key":"x"},"human_consent_confirmed":true}',
        ),
        dynamodb=NoCall(), secrets_client=NoCall(), table_name="mesa",
    )
    assert response["statusCode"] == 400
    assert "primary_connection_id" in response["body"]


def test_iot_connection_credentials_are_saved_as_secret_reference_only():
    import json
    import mesa.api as api
    class DB:
        def __init__(self): self.items = []
        def put_item(self, **kwargs): self.items.append(kwargs["Item"])
    class Secrets:
        def __init__(self): self.value = None
        def create_secret(self, **kwargs):
            self.value = kwargs["SecretString"]
            return {"ARN": "arn:aws:secretsmanager:region:account:secret:mesa/iot/primary"}
    db, secrets = DB(), Secrets()
    response = api.save_connection_credentials_endpoint(
        participant_event(groups=["merchant_owners"], body=json.dumps({
            "provider": "iot", "connection_id": "primary",
            "webhook_url": "https://device-bridge.example.com/actuate",
            "credentials": {"bearer_token": "iot-bearer", "device_secret": "device-signing-secret-long"},
            "human_consent_confirmed": True,
        })),
        dynamodb=db, secrets_client=secrets, table_name="mesa",
    )
    body = json.loads(response["body"])
    assert response["statusCode"] == 201
    assert body["secret_returned"] is False
    assert "iot-bearer" not in response["body"]
    assert "device-signing-secret-long" not in response["body"]
    assert json.loads(secrets.value)["device_secret"] == "device-signing-secret-long"
    assert db.items[0]["connection_status"]["S"] == "PENDING_VERIFICATION"



def test_handler_returns_cors_only_for_registered_production_origins(monkeypatch):
    import mesa.api as api

    monkeypatch.setenv(
        "MESA_WEB_ORIGINS",
        "https://mesa-zeta-six.vercel.app,https://mesa-jmarin-1113.vercel.app",
    )
    allowed = api.handler(
        {"httpMethod": "GET", "path": "/health", "resource": "/health",
         "headers": {"origin": "https://mesa-zeta-six.vercel.app"}},
        None,
    )
    assert allowed["headers"]["access-control-allow-origin"] == "https://mesa-zeta-six.vercel.app"

    legacy_alias = api.handler(
        {"httpMethod": "GET", "path": "/health", "resource": "/health",
         "headers": {"Origin": "https://mesa-jmarin-1113.vercel.app"}},
        None,
    )
    assert legacy_alias["headers"]["access-control-allow-origin"] == "https://mesa-jmarin-1113.vercel.app"

    untrusted = api.handler(
        {"httpMethod": "GET", "path": "/health", "resource": "/health",
         "headers": {"origin": "https://attacker.example"}},
        None,
    )
    assert "access-control-allow-origin" not in untrusted["headers"]


def test_all_lambda_response_helpers_use_the_configured_cors_origin():
    from mesa.needs_api import _response as needs_response
    from mesa.product_evidence_api import response as evidence_response

    expected = "https://mesa-zeta-six.vercel.app"
    assert needs_response(200, {})["headers"]["access-control-allow-origin"] == expected
    assert evidence_response(200, {})["headers"]["access-control-allow-origin"] == expected
