from __future__ import annotations

from mesa.connector_hub import ConnectorHub, MCPTool
from mesa.contracts import Actor
from mesa.mcp_runtime import MCPResponse, MCPRuntime, MCPProtocolError


class MemoryDynamo:
    def __init__(self): self.items = {}
    def put_item(self, **kwargs):
        item = kwargs["Item"]
        key = (item["operation_id"]["S"], item["record_key"]["S"])
        if key in self.items: raise RuntimeError("conditional conflict")
        self.items[key] = item
    def get_item(self, **kwargs):
        key = (kwargs["Key"]["operation_id"]["S"], kwargs["Key"]["record_key"]["S"])
        return {"Item": self.items.get(key)}
    def update_item(self, **kwargs):
        key = (kwargs["Key"]["operation_id"]["S"], kwargs["Key"]["record_key"]["S"])
        item = self.items[key]
        values = kwargs["ExpressionAttributeValues"]
        if ":status" in values: item["status"] = values[":status"]
        if ":protocol" in values:
            item["negotiated_protocol"] = values[":protocol"]
            item["session_id"] = values[":session"]
            item["server_version"] = values[":version"]


class FakeTransport:
    def __init__(self):
        self.calls = []
    def post(self, url, payload, *, bearer_token, session_id=None, protocol_version=None):
        self.calls.append((payload, session_id, protocol_version))
        method = payload.get("method")
        if method == "initialize":
            return MCPResponse({"jsonrpc": "2.0", "id": 1, "result": {
                "protocolVersion": "2025-03-26", "capabilities": {"tools": {}},
                "serverInfo": {"name": "test-mcp", "version": "1.2.3"},
            }}, "session-1", "2025-03-26")
        if method == "notifications/initialized":
            return MCPResponse({"jsonrpc": "2.0", "method": method}, "session-1", "2025-03-26")
        if method == "tools/list":
            return MCPResponse({"jsonrpc": "2.0", "id": 2, "result": {"tools": [{
                "name": "catalog_search", "description": "Search supplier catalog",
                "inputSchema": {"type": "object", "properties": {"query": {"type": "string"}},
                                "required": ["query"], "additionalProperties": False},
                "annotations": {"mesaScopes": ["catalog.read"]},
            }]}}, "session-1", "2025-03-26")
        if method == "tools/call":
            return MCPResponse({"jsonrpc": "2.0", "id": 3, "result": {
                "content": [{"type": "text", "text": "one observed product"}],
            }}, "session-1", "2025-03-26")
        raise AssertionError(method)


def _runtime():
    db = MemoryDynamo()
    hub = ConnectorHub(client=db, table_name="mesa")
    registered = hub.register_mcp_server(
        owner_id="merchant-owner", actor_id="merchant-owner", server_name="supplier",
        server_url="https://mcp.example.com", scopes=("catalog.read",),
        human_consent_confirmed=True, secret_reference="secretsmanager:mesa/mcp/supplier",
    )
    traces = []
    transport = FakeTransport()
    def loader(owner, connector):
        item = db.get_item(TableName="mesa", Key={
            "operation_id": {"S": f"CONNECTOR#{owner}"},
            "record_key": {"S": f"MCP#{connector}"},
        })["Item"]
        return {"status": item["status"]["S"], "server_url": item["server_url"]["S"],
                "bearer_token": "opaque-test-token"}
    runtime = MCPRuntime(hub=hub, transport=transport, server_loader=loader,
                         trace_writer=lambda **event: traces.append(event))
    return db, hub, registered, runtime, transport, traces


def test_mcp_handshake_initializes_discovers_and_persists_session():
    db, hub, registered, runtime, transport, traces = _runtime()
    result = runtime.handshake_and_discover(owner_id="merchant-owner",
                                             connector_id=registered["connector_id"])
    assert result["tools_discovered"] == 1
    assert result["protocol_version"] == "2025-03-26"
    record = db.get_item(TableName="mesa", Key={
        "operation_id": {"S": "CONNECTOR#merchant-owner"},
        "record_key": {"S": f"MCP#{registered['connector_id']}"},
    })["Item"]
    assert record["status"]["S"] == "DISCOVERED"
    assert record["session_id"]["S"] == "session-1"
    assert traces[0]["event_type"] == "MCP_HANDSHAKE_COMPLETED"


def test_mcp_tool_call_rejects_missing_principal_permission_before_network():
    db, hub, registered, runtime, transport, traces = _runtime()
    runtime.handshake_and_discover(owner_id="merchant-owner", connector_id=registered["connector_id"])
    before = len(transport.calls)
    try:
        runtime.call_tool(owner_id="merchant-owner", connector_id=registered["connector_id"],
            operation_id="operation-1", tool_name="catalog_search", principal_type="agent",
            principal_id="supplier_discovery", required_scopes=("catalog.read",),
            arguments={"query": "coffee"})
    except Exception as exc:
        assert "not authorized" in str(exc)
    else:
        raise AssertionError("unauthorized tool call unexpectedly succeeded")
    assert len(transport.calls) == before


def test_mcp_tool_call_records_arguments_and_result_after_explicit_grant():
    db, hub, registered, runtime, transport, traces = _runtime()
    connector_id = registered["connector_id"]
    runtime.handshake_and_discover(owner_id="merchant-owner", connector_id=connector_id)
    hub.grant_tool_permission(owner_id="merchant-owner", actor_id="merchant-owner",
        connector_id=connector_id, tool_name="catalog_search", principal_type="agent",
        principal_id="catalog_researcher", scopes=("catalog.read",), human_consent_confirmed=True)
    result = runtime.call_tool(owner_id="merchant-owner", connector_id=connector_id,
        operation_id="operation-1", tool_name="catalog_search", principal_type="agent",
        principal_id="catalog_researcher", required_scopes=("catalog.read",),
        arguments={"query": "coffee"})
    assert result["content"][0]["text"] == "one observed product"
    trace = traces[-1]
    assert trace["event_type"] == "MCP_TOOL_CALL"
    assert trace["payload"]["arguments"] == {"query": "coffee"}
    assert trace["payload"]["result"] == result
    assert len(trace["payload"]["arguments_sha256"]) == 64
    assert len(trace["payload"]["result_sha256"]) == 64


def test_mcp_schema_rejects_undeclared_arguments_before_network():
    db, hub, registered, runtime, transport, traces = _runtime()
    runtime.handshake_and_discover(owner_id="merchant-owner", connector_id=registered["connector_id"])
    hub.grant_tool_permission(owner_id="merchant-owner", actor_id="merchant-owner",
        connector_id=registered["connector_id"], tool_name="catalog_search", principal_type="agent",
        principal_id="catalog_researcher", scopes=("catalog.read",), human_consent_confirmed=True)
    before = len(transport.calls)
    try:
        runtime.call_tool(owner_id="merchant-owner", connector_id=registered["connector_id"],
            operation_id="operation-1", tool_name="catalog_search", principal_type="agent",
            principal_id="catalog_researcher", required_scopes=("catalog.read",),
            arguments={"query": "coffee", "spend": True})
    except MCPProtocolError:
        pass
    else:
        raise AssertionError("undeclared arguments were accepted")
    assert len(transport.calls) == before
