"""Operational MCP Streamable HTTP client with explicit per-principal tool authority.

Implements initialize, tools/list and tools/call. Network redirects are disabled;
only previously validated public HTTPS URLs are accepted by the registry.
"""
from __future__ import annotations

import json
import hashlib
import socket
import ssl
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable, Mapping
from uuid import uuid4

from mesa.connector_hub import ConnectorError, ConnectorHub, MCPTool, validate_public_https_url


class MCPProtocolError(RuntimeError):
    pass


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


@dataclass(frozen=True, slots=True)
class MCPResponse:
    body: Mapping[str, Any]
    session_id: str | None
    protocol_version: str | None


class MCPHttpTransport:
    """Minimal MCP Streamable HTTP transport; no redirect or non-HTTPS fallback."""

    def __init__(self, *, timeout_seconds: float = 12.0, opener: Any = None):
        if timeout_seconds <= 0 or timeout_seconds > 60:
            raise ValueError("MCP timeout must be between 0 and 60 seconds.")
        self.timeout_seconds = timeout_seconds
        self.opener = opener or urllib.request.build_opener(_NoRedirect())

    def post(self, url: str, payload: Mapping[str, Any], *, bearer_token: str,
             session_id: str | None = None, protocol_version: str | None = None) -> MCPResponse:
        normalized, _ = validate_public_https_url(url)
        body = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "Authorization": f"Bearer {bearer_token}",
            "MCP-Protocol-Version": protocol_version or "2025-03-26",
        }
        if session_id:
            headers["MCP-Session-Id"] = session_id
        request = urllib.request.Request(normalized, data=body, headers=headers, method="POST")
        try:
            response = self.opener.open(request, timeout=self.timeout_seconds)
            raw = response.read(2_000_001)
            if len(raw) > 2_000_000:
                raise MCPProtocolError("MCP response exceeds the 2 MB limit.")
            content_type = response.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
            new_session = response.headers.get("MCP-Session-Id") or session_id
            version = response.headers.get("MCP-Protocol-Version") or protocol_version
        except urllib.error.HTTPError as exc:
            raise MCPProtocolError(f"MCP server returned HTTP {exc.code}.") from exc
        except (urllib.error.URLError, TimeoutError, socket.timeout, OSError, ssl.SSLError) as exc:
            raise MCPProtocolError("MCP server did not return a confirmed response.") from exc
        if not raw and payload.get("method") == "notifications/initialized":
            decoded = {"jsonrpc": "2.0", "method": "notifications/initialized"}
        elif content_type == "application/json":
            try:
                decoded = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise MCPProtocolError("MCP server returned invalid JSON.") from exc
        elif content_type == "text/event-stream":
            decoded = self._last_json_rpc_result(raw.decode("utf-8"))
        else:
            raise MCPProtocolError("MCP server returned an unsupported content type.")
        if not isinstance(decoded, dict):
            raise MCPProtocolError("MCP JSON-RPC response must be an object.")
        return MCPResponse(decoded, new_session, version)

    @staticmethod
    def _last_json_rpc_result(stream: str) -> dict[str, Any]:
        messages = []
        for frame in stream.replace("\r\n", "\n").split("\n\n"):
            data = "\n".join(line[5:].lstrip() for line in frame.splitlines() if line.startswith("data:"))
            if data and data != "[DONE]":
                try:
                    messages.append(json.loads(data))
                except json.JSONDecodeError as exc:
                    raise MCPProtocolError("MCP event stream contains invalid JSON.") from exc
        if not messages:
            raise MCPProtocolError("MCP event stream contained no JSON-RPC response.")
        return messages[-1]


def _rpc_result(response: MCPResponse, request_id: int) -> Mapping[str, Any]:
    body = response.body
    if body.get("jsonrpc") != "2.0" or body.get("id") != request_id:
        raise MCPProtocolError("MCP JSON-RPC response ID or version does not match the request.")
    if body.get("error"):
        error = body["error"]
        code = error.get("code") if isinstance(error, dict) else "unknown"
        raise MCPProtocolError(f"MCP JSON-RPC request failed ({code}).")
    result = body.get("result")
    if not isinstance(result, dict):
        raise MCPProtocolError("MCP JSON-RPC response omitted its result object.")
    return result


def _validate_arguments(schema: Mapping[str, Any], arguments: Mapping[str, Any]) -> None:
    if schema.get("type") != "object" or not isinstance(arguments, Mapping):
        raise MCPProtocolError("MCP tool arguments must satisfy an object schema.")
    properties = schema.get("properties", {})
    required = schema.get("required", [])
    if not isinstance(properties, dict) or not isinstance(required, list):
        raise MCPProtocolError("MCP tool schema is malformed.")
    if any(key not in arguments for key in required):
        raise MCPProtocolError("MCP tool call omitted a required argument.")
    if schema.get("additionalProperties") is False and any(key not in properties for key in arguments):
        raise MCPProtocolError("MCP tool call contains an undeclared argument.")
    types = {"string": str, "integer": int, "number": (int, float), "boolean": bool, "object": dict, "array": list}
    for key, value in arguments.items():
        spec = properties.get(key)
        if not isinstance(spec, dict):
            if schema.get("additionalProperties") is False:
                raise MCPProtocolError("MCP tool call contains an undeclared argument.")
            continue
        expected = types.get(spec.get("type"))
        if expected and (not isinstance(value, expected) or (spec.get("type") == "integer" and isinstance(value, bool))):
            raise MCPProtocolError(f"MCP tool argument '{key}' has the wrong type.")


class MCPRuntime:
    """Connects registry permissions to real MCP handshake, discovery and tool calls."""

    def __init__(self, *, hub: ConnectorHub, transport: MCPHttpTransport,
                 server_loader: Callable[[str, str], Mapping[str, Any]],
                 trace_writer: Callable[..., Any]):
        self.hub = hub
        self.transport = transport
        self.server_loader = server_loader
        self.trace_writer = trace_writer

    def handshake_and_discover(self, *, owner_id: str, connector_id: str,
                              operation_id: str | None = None) -> dict[str, Any]:
        server = self.server_loader(owner_id, connector_id)
        if server.get("status") not in {"PENDING_VERIFICATION", "DISCOVERED"}:
            raise MCPProtocolError("MCP server is not eligible for handshake.")
        url = str(server["server_url"])
        token = str(server["bearer_token"])
        initialize_id = 1
        initialized = self.transport.post(url, {
            "jsonrpc": "2.0", "id": initialize_id, "method": "initialize",
            "params": {"protocolVersion": "2025-03-26", "capabilities": {},
                       "clientInfo": {"name": "mesa", "version": "1.0.0"}},
        }, bearer_token=token)
        init_result = _rpc_result(initialized, initialize_id)
        protocol = init_result.get("protocolVersion")
        server_info = init_result.get("serverInfo", {})
        if protocol not in {"2025-03-26", "2025-06-18"} or not isinstance(server_info, dict):
            raise MCPProtocolError("MCP server negotiated an unsupported protocol version.")
        self.transport.post(url, {
            "jsonrpc": "2.0", "method": "notifications/initialized", "params": {},
        }, bearer_token=token, session_id=initialized.session_id, protocol_version=protocol)
        listed = self.transport.post(url, {
            "jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {},
        }, bearer_token=token, session_id=initialized.session_id, protocol_version=protocol)
        result = _rpc_result(listed, 2)
        raw_tools = result.get("tools")
        if not isinstance(raw_tools, list) or len(raw_tools) > 500:
            raise MCPProtocolError("MCP tools/list response is malformed or exceeds the 500-tool limit.")
        tools = []
        for raw in raw_tools:
            if not isinstance(raw, dict) or not isinstance(raw.get("inputSchema"), dict):
                raise MCPProtocolError("MCP tools/list returned a malformed tool definition.")
            tools.append(MCPTool(
                name=raw.get("name", ""), description=raw.get("description", ""),
                input_schema=raw["inputSchema"],
                declared_scopes=tuple(raw.get("annotations", {}).get("mesaScopes", ())),
            ))
        discovered = self.hub.register_discovered_tools(
            owner_id=owner_id, connector_id=connector_id, tools=tuple(tools),
        )
        self.hub.client.update_item(
            TableName=self.hub.table_name,
            Key={"operation_id": {"S": f"CONNECTOR#{owner_id}"},
                 "record_key": {"S": f"MCP#{connector_id}"}},
            UpdateExpression="SET negotiated_protocol = :protocol, session_id = :session, server_version = :version",
            ExpressionAttributeValues={
                ":protocol": {"S": protocol},
                ":session": {"S": initialized.session_id or ""},
                ":version": {"S": str(server_info.get("version", "NOT_REPORTED"))},
            },
            ConditionExpression="#status = :discovered",
            ExpressionAttributeNames={"#status": "status"},
        )
        self.trace_writer(owner_id=owner_id, connector_id=connector_id,
                          operation_id=operation_id, event_type="MCP_HANDSHAKE_COMPLETED",
                          payload={"protocol_version": protocol, "server_info": server_info,
                                   "tools": [tool.name for tool in tools]})
        return {**discovered, "protocol_version": protocol, "server_info": server_info}

    def call_tool(self, *, owner_id: str, connector_id: str,
                  operation_id: str, tool_name: str,
                  principal_type: str, principal_id: str, required_scopes: tuple[str, ...],
                  arguments: Mapping[str, Any]) -> dict[str, Any]:
        tool = self.hub.client.get_item(TableName=self.hub.table_name, Key={
            "operation_id": {"S": f"CONNECTOR#{owner_id}"},
            "record_key": {"S": f"MCP_TOOL#{connector_id}#{tool_name}"},
        }, ConsistentRead=True).get("Item")
        if not tool:
            raise ConnectorError("MCP tool is not registered for this server.")
        required_scopes = tuple(json.loads(tool.get("declared_scopes_json", {}).get("S", "[]")))
        if not required_scopes or not self.hub.tool_permission(
            owner_id=owner_id, connector_id=connector_id, tool_name=tool_name,
            principal_type=principal_type, principal_id=principal_id,
            required_scopes=required_scopes,
        ):
            raise ConnectorError("MCP tool execution is not authorized for this principal and scope.")
        stored_server = self.hub.client.get_item(TableName=self.hub.table_name, Key={
            "operation_id": {"S": f"CONNECTOR#{owner_id}"},
            "record_key": {"S": f"MCP#{connector_id}"},
        }, ConsistentRead=True).get("Item")
        if not stored_server or stored_server.get("status", {}).get("S") != "DISCOVERED":
            raise ConnectorError("MCP server is not in the discovered state.")
        # Secret retrieval and outbound network access happen only after the exact permission check.
        server = self.server_loader(owner_id, connector_id)
        if server.get("status") != "DISCOVERED":
            raise ConnectorError("MCP server must complete handshake and discovery before tool execution.")
        schema = json.loads(tool["input_schema_json"]["S"])
        _validate_arguments(schema, arguments)
        response = self.transport.post(str(server["server_url"]), {
            "jsonrpc": "2.0", "id": 3, "method": "tools/call",
            "params": {"name": tool_name, "arguments": dict(arguments)},
        }, bearer_token=str(server["bearer_token"]),
           session_id=stored_server.get("session_id", {}).get("S") or None,
           protocol_version=stored_server.get("negotiated_protocol", {}).get("S") or "2025-03-26")
        result = _rpc_result(response, 3)
        safe_result = {"isError": result.get("isError") is True,
                       "content": result.get("content", [])}
        arguments_hash = hashlib.sha256(json.dumps(
            dict(arguments), sort_keys=True, separators=(",", ":"), ensure_ascii=False,
            allow_nan=False).encode("utf-8")).hexdigest()
        result_hash = hashlib.sha256(json.dumps(
            safe_result, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
            allow_nan=False).encode("utf-8")).hexdigest()
        self.trace_writer(owner_id=owner_id, operation_id=operation_id,
                          connector_id=connector_id, server_version=stored_server.get("server_version", {}).get("S", "NOT_REPORTED"),
                          protocol_version=stored_server.get("negotiated_protocol", {}).get("S", "NOT_REPORTED"),
                          event_type="MCP_TOOL_CALL",
                          payload={"tool_name": tool_name, "principal_type": principal_type,
                                   "principal_id": principal_id, "arguments": dict(arguments),
                                   "arguments_sha256": arguments_hash,
                                   "result": safe_result, "result_sha256": result_hash})
        return safe_result
