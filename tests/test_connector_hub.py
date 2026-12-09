import pytest
from mesa.connector_hub import (
    ConnectorError, ConnectorHub, MCPTool, discover_connector_url, validate_public_https_url,
)

def test_url_discovery_is_metadata_only_and_detects_shopify():
    candidate = discover_connector_url("https://store-1.myshopify.com/admin")
    assert candidate.provider_hint == "shopify"
    assert candidate.discovery_status == "METADATA_ONLY"
    assert "shopify_admin_api_token" in candidate.required_setup

@pytest.mark.parametrize("url", [
    "http://example.com", "https://localhost", "https://127.0.0.1",
    "https://10.0.0.4", "https://169.254.169.254/latest/meta-data",
    "https://user:pass@example.com", "https://example.com:8443",
    "https://example.com:invalid", "https://example.com/?access_token=secret",
])
def test_unsafe_or_non_https_urls_are_rejected(url):
    with pytest.raises(ConnectorError):
        validate_public_https_url(url)

def test_public_https_url_is_normalized():
    normalized, host = validate_public_https_url("https://EXAMPLE.com/path/")
    assert normalized == "https://example.com/path"
    assert host == "example.com"

class MemoryDynamo:
    def __init__(self):
        self.items = {}
    def put_item(self, **kwargs):
        item = kwargs["Item"]
        key = (item["operation_id"]["S"], item["record_key"]["S"])
        if key in self.items:
            raise RuntimeError("conditional conflict")
        self.items[key] = item
    def get_item(self, **kwargs):
        key = (kwargs["Key"]["operation_id"]["S"], kwargs["Key"]["record_key"]["S"])
        return {"Item": self.items.get(key)}
    def update_item(self, **kwargs):
        key = (kwargs["Key"]["operation_id"]["S"], kwargs["Key"]["record_key"]["S"])
        item = self.items[key]
        item["status"] = kwargs["ExpressionAttributeValues"][":status"]

def test_mcp_registration_requires_owner_consent_and_secret_reference():
    hub = ConnectorHub(client=MemoryDynamo(), table_name="mesa")
    with pytest.raises(ConnectorError):
        hub.register_mcp_server(owner_id="owner", actor_id="intruder", server_name="x",
            server_url="https://mcp.example.com", scopes=("catalog.read",),
            human_consent_confirmed=True, secret_reference="secretsmanager:mesa/mcp/x")
    with pytest.raises(ConnectorError):
        hub.register_mcp_server(owner_id="owner", actor_id="owner", server_name="x",
            server_url="https://mcp.example.com", scopes=("admin.*",),
            human_consent_confirmed=True, secret_reference="secretsmanager:mesa/mcp/x")

def test_mcp_tools_are_registered_but_never_authorized_to_execute():
    db = MemoryDynamo()
    hub = ConnectorHub(client=db, table_name="mesa")
    registered = hub.register_mcp_server(owner_id="owner", actor_id="owner", server_name="supplier",
        server_url="https://mcp.example.com", scopes=("catalog.read",),
        human_consent_confirmed=True, secret_reference="secretsmanager:mesa/mcp/supplier")
    tool = MCPTool("search_catalog", "Search product catalog", {"type": "object", "properties": {}},
                   ("catalog.read",))
    result = hub.register_discovered_tools(owner_id="owner", connector_id=registered["connector_id"],
                                             tools=(tool,))
    assert result["tools_discovered"] == 1
    assert result["execution_authorized"] is False
    stored = db.items[("CONNECTOR#owner", f"MCP_TOOL#{registered['connector_id']}#search_catalog")]
    assert stored["execution_status"]["S"] == "NOT_AUTHORIZED"

def test_mcp_tool_cannot_expand_server_scopes():
    db = MemoryDynamo()
    hub = ConnectorHub(client=db, table_name="mesa")
    registered = hub.register_mcp_server(owner_id="owner", actor_id="owner", server_name="supplier",
        server_url="https://mcp.example.com", scopes=("catalog.read",),
        human_consent_confirmed=True, secret_reference="secretsmanager:mesa/mcp/supplier")
    tool = MCPTool("place_order", "Place order", {"type": "object"}, ("orders.create",))
    with pytest.raises(ConnectorError):
        hub.register_discovered_tools(owner_id="owner", connector_id=registered["connector_id"], tools=(tool,))


def test_woocommerce_rest_path_is_detected_without_assuming_the_store_domain():
    candidate = discover_connector_url("https://merchant.example.com/wp-json/wc/v3")
    assert candidate.provider_hint == "woocommerce"
    assert candidate.discovery_status == "METADATA_ONLY"


def test_mcp_tool_permissions_are_scoped_to_one_principal_and_declared_scopes():
    db = MemoryDynamo()
    hub = ConnectorHub(client=db, table_name="mesa")
    registered = hub.register_mcp_server(owner_id="owner", actor_id="owner", server_name="supplier",
        server_url="https://mcp.example.com", scopes=("catalog.read", "inventory.read"),
        human_consent_confirmed=True, secret_reference="secretsmanager:mesa/mcp/supplier")
    tool = MCPTool("search_catalog", "Search catalog", {"type": "object"},
                   ("catalog.read", "inventory.read"))
    hub.register_discovered_tools(owner_id="owner", connector_id=registered["connector_id"], tools=(tool,))
    grant = hub.grant_tool_permission(
        owner_id="owner", actor_id="owner", connector_id=registered["connector_id"],
        tool_name="search_catalog", principal_type="agent", principal_id="catalog_researcher",
        scopes=("catalog.read",), human_consent_confirmed=True,
    )
    assert grant["execution_authorized"] is True
    assert hub.tool_permission(owner_id="owner", connector_id=registered["connector_id"],
        tool_name="search_catalog", principal_type="agent", principal_id="catalog_researcher",
        required_scopes=("catalog.read",))
    assert not hub.tool_permission(owner_id="owner", connector_id=registered["connector_id"],
        tool_name="search_catalog", principal_type="agent", principal_id="supplier_discovery",
        required_scopes=("catalog.read",))
    assert not hub.tool_permission(owner_id="owner", connector_id=registered["connector_id"],
        tool_name="search_catalog", principal_type="agent", principal_id="catalog_researcher",
        required_scopes=("inventory.read",))


def test_mcp_permission_cannot_be_granted_without_owner_consent_or_expanded_scope():
    db = MemoryDynamo()
    hub = ConnectorHub(client=db, table_name="mesa")
    registered = hub.register_mcp_server(owner_id="owner", actor_id="owner", server_name="supplier",
        server_url="https://mcp.example.com", scopes=("catalog.read",),
        human_consent_confirmed=True, secret_reference="secretsmanager:mesa/mcp/supplier")
    tool = MCPTool("search_catalog", "Search catalog", {"type": "object"}, ("catalog.read",))
    hub.register_discovered_tools(owner_id="owner", connector_id=registered["connector_id"], tools=(tool,))
    with pytest.raises(ConnectorError):
        hub.grant_tool_permission(owner_id="owner", actor_id="intruder",
            connector_id=registered["connector_id"], tool_name="search_catalog",
            principal_type="user", principal_id="buyer-1", scopes=("catalog.read",),
            human_consent_confirmed=True)
    with pytest.raises(ConnectorError):
        hub.grant_tool_permission(owner_id="owner", actor_id="owner",
            connector_id=registered["connector_id"], tool_name="search_catalog",
            principal_type="user", principal_id="buyer-1", scopes=("orders.create",),
            human_consent_confirmed=True)


def test_store_registration_persists_platform_and_keeps_write_execution_blocked():
    db = MemoryDynamo()
    hub = ConnectorHub(client=db, table_name="mesa")
    result = hub.register_store_connector(
        owner_actor_id="merchant-owner-1", merchant_id="merchant-1",
        actor_id="merchant-owner-1", store_url="https://shop-one.myshopify.com",
        scopes=("catalog.read", "inventory.read", "orders.create"),
        human_consent_confirmed=True,
        secret_reference="secretsmanager:mesa/merchants/merchant-1/store-connection",
    )
    record = db.items[("CONNECTOR#merchant-owner-1", f"STORE#{result['connector_id']}")]
    assert result["platform"] == "shopify"
    assert result["write_execution_authorized"] is False
    assert record["capabilities_json"]["S"].find('"write_execution": "NOT_AUTHORIZED"') >= 0
    assert record["status"]["S"] == "PENDING_CREDENTIAL_VERIFICATION"


def test_store_registration_rejects_missing_consent_and_unknown_platform():
    hub = ConnectorHub(client=MemoryDynamo(), table_name="mesa")
    with pytest.raises(ConnectorError, match="consent"):
        hub.register_store_connector(
            owner_actor_id="owner", merchant_id="merchant", actor_id="owner",
            store_url="https://shop.example.com", scopes=("catalog.read",),
            human_consent_confirmed=False, secret_reference="secretsmanager:mesa/store",
        )
