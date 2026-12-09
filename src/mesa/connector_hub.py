"""MESA connector registry and safe URL/MCP capability discovery.

Discovery is metadata-only. A URL or MCP tool declaration never grants access,
consent, permission to execute, or permission to spend.
"""
from __future__ import annotations
import ipaddress
import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Mapping
from urllib.parse import urlsplit
from uuid import uuid4


class ConnectorError(ValueError):
    pass

ALLOWED_SCOPES = frozenset({
    "catalog.read", "inventory.read", "orders.read", "orders.create",
    "fulfillment.read", "fulfillment.create", "payments.read",
})
CONNECTOR_STATUSES = frozenset({"PENDING_VERIFICATION", "DISCOVERED", "ACTIVE", "REVOKED"})


@dataclass(frozen=True, slots=True)
class ConnectorCandidate:
    submitted_url: str
    normalized_url: str
    host: str
    provider_hint: str
    required_setup: tuple[str, ...]
    discovery_status: str = "METADATA_ONLY"


@dataclass(frozen=True, slots=True)
class MCPTool:
    name: str
    description: str
    input_schema: Mapping[str, Any]
    declared_scopes: tuple[str, ...]


def validate_public_https_url(value: str) -> tuple[str, str]:
    if not isinstance(value, str) or not value.strip() or len(value) > 2048:
        raise ConnectorError("A valid connector URL is required.")
    parsed = urlsplit(value.strip())
    if parsed.scheme.lower() != "https" or not parsed.hostname:
        raise ConnectorError("Connector URLs must use HTTPS and include a host.")
    if parsed.username or parsed.password or parsed.fragment or parsed.query:
        raise ConnectorError("Connector URL must not include credentials, query parameters, or a fragment.")
    host = parsed.hostname.rstrip(".").lower()
    if host == "localhost" or host.endswith(".localhost") or host.endswith(".local"):
        raise ConnectorError("Local and private network hosts are not allowed.")
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        address = None
    if address is not None:
        raise ConnectorError("Connector URLs must use a public DNS name, not an IP literal.")
    if not re.fullmatch(r"(?=.{1,253}$)([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}", host):
        raise ConnectorError("Connector host is not a valid public DNS name.")
    try:
        port = parsed.port
    except ValueError as exc:
        raise ConnectorError("Connector URL port is invalid.") from exc
    if port not in (None, 443):
        raise ConnectorError("Connector URLs may use only the standard HTTPS port.")
    path = parsed.path.rstrip("/")
    normalized = f"https://{host}{path}"
    return normalized, host


def discover_connector_url(value: str) -> ConnectorCandidate:
    normalized, host = validate_public_https_url(value)
    if host == "myshopify.com" or host.endswith(".myshopify.com"):
        provider = "shopify"
        setup = ("merchant_owner_consent", "shopify_admin_api_token", "catalog.read")
    elif "woocommerce" in host or "/wp-json/wc/" in urlsplit(normalized).path.lower():
        provider = "woocommerce"
        setup = ("merchant_owner_consent", "woocommerce_api_credentials", "catalog.read")
    else:
        provider = "generic_https_or_mcp"
        setup = ("identify_protocol", "verify_owner", "declare_scopes", "approve_connection")
    return ConnectorCandidate(value, normalized, host, provider, setup)


def _validate_tool(tool: MCPTool) -> None:
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,96}", tool.name):
        raise ConnectorError("MCP tool name is invalid.")
    if not isinstance(tool.description, str) or len(tool.description) > 2000:
        raise ConnectorError("MCP tool description is invalid.")
    if not isinstance(tool.input_schema, Mapping) or tool.input_schema.get("type") != "object":
        raise ConnectorError("MCP tool input schema must declare an object.")
    if not tool.declared_scopes or not set(tool.declared_scopes).issubset(ALLOWED_SCOPES):
        raise ConnectorError("MCP tool requests scopes outside the MESA allowlist.")


class ConnectorHub:
    def __init__(self, *, client: Any, table_name: str):
        self.client = client
        self.table_name = table_name

    def register_mcp_server(self, *, owner_id: str, actor_id: str, server_name: str,
                            server_url: str, scopes: tuple[str, ...],
                            human_consent_confirmed: bool,
                            secret_reference: str) -> dict[str, str]:
        if not owner_id or actor_id != owner_id:
            raise ConnectorError("Only the authenticated connector owner may register this server.")
        if not human_consent_confirmed:
            raise ConnectorError("Explicit human consent is required before registration.")
        if not isinstance(server_name, str) or not server_name.strip() or len(server_name) > 120:
            raise ConnectorError("MCP server name is invalid.")
        normalized, host = validate_public_https_url(server_url)
        if not scopes or not set(scopes).issubset(ALLOWED_SCOPES):
            raise ConnectorError("Requested connector scopes are not allowed.")
        if not secret_reference.startswith("secretsmanager:"):
            raise ConnectorError("Credentials must be referenced through Secrets Manager.")
        connector_id = str(uuid4())
        created_at = datetime.now(timezone.utc).isoformat()
        item = {
            "operation_id": {"S": f"CONNECTOR#{owner_id}"},
            "record_key": {"S": f"MCP#{connector_id}"},
            "connector_id": {"S": connector_id},
            "connector_type": {"S": "MCP"},
            "owner_id": {"S": owner_id},
            "server_name": {"S": server_name.strip()},
            "server_url": {"S": normalized},
            "server_host": {"S": host},
            "requested_scopes_json": {"S": json.dumps(sorted(scopes))},
            "secret_reference": {"S": secret_reference},
            "status": {"S": "PENDING_VERIFICATION"},
            "human_consent": {"BOOL": True},
            "created_at": {"S": created_at},
            "epistemic_status": {"S": "DECLARED"},
        }
        self.client.put_item(TableName=self.table_name, Item=item,
            ConditionExpression="attribute_not_exists(operation_id) AND attribute_not_exists(record_key)")
        return {"connector_id": connector_id, "status": "PENDING_VERIFICATION",
                "server_url": normalized, "epistemic_status": "DECLARED"}

    def register_store_connector(self, *, owner_actor_id: str, merchant_id: str,
                                 actor_id: str, store_url: str, scopes: tuple[str, ...],
                                 human_consent_confirmed: bool,
                                 secret_reference: str) -> dict[str, Any]:
        """Register a merchant store with explicit consent; writes remain unauthorized."""
        if not owner_actor_id or actor_id != owner_actor_id or not merchant_id:
            raise ConnectorError("Authenticated merchant owner and merchant identity are required.")
        if not human_consent_confirmed:
            raise ConnectorError("Explicit merchant-owner consent is required.")
        candidate = discover_connector_url(store_url)
        if candidate.provider_hint not in {"shopify", "woocommerce"}:
            raise ConnectorError("Store platform could not be identified as Shopify or WooCommerce.")
        if not scopes or not set(scopes).issubset(ALLOWED_SCOPES):
            raise ConnectorError("Requested store scopes are outside the MESA allowlist.")
        if not secret_reference.startswith("secretsmanager:"):
            raise ConnectorError("Store credentials must be referenced through Secrets Manager.")
        connector_id = str(uuid4())
        created_at = datetime.now(timezone.utc).isoformat()
        capabilities = {
            "catalog_read": "catalog.read" in scopes,
            "inventory_read": "inventory.read" in scopes,
            "orders_read": "orders.read" in scopes,
            "orders_create_declared": "orders.create" in scopes,
            "fulfillment_create_declared": "fulfillment.create" in scopes,
            "write_execution": "NOT_AUTHORIZED",
            "credential_verification": "PENDING",
        }
        self.client.put_item(TableName=self.table_name, Item={
            "operation_id": {"S": f"CONNECTOR#{owner_actor_id}"},
            "record_key": {"S": f"STORE#{connector_id}"},
            "connector_id": {"S": connector_id},
            "connector_type": {"S": "MERCHANT_STORE"},
            "owner_actor_id": {"S": owner_actor_id},
            "merchant_id": {"S": merchant_id},
            "store_url": {"S": candidate.normalized_url},
            "store_host": {"S": candidate.host},
            "platform": {"S": candidate.provider_hint},
            "scopes_json": {"S": json.dumps(sorted(scopes))},
            "capabilities_json": {"S": json.dumps(capabilities, sort_keys=True)},
            "secret_reference": {"S": secret_reference},
            "status": {"S": "PENDING_CREDENTIAL_VERIFICATION"},
            "human_consent": {"BOOL": True},
            "created_at": {"S": created_at},
            "epistemic_status": {"S": "DECLARED"},
        }, ConditionExpression="attribute_not_exists(operation_id) AND attribute_not_exists(record_key)")
        return {"connector_id": connector_id, "merchant_id": merchant_id,
                "store_url": candidate.normalized_url, "platform": candidate.provider_hint,
                "status": "PENDING_CREDENTIAL_VERIFICATION",
                "capabilities": capabilities, "write_execution_authorized": False,
                "epistemic_status": "DECLARED"}

    def grant_tool_permission(self, *, owner_id: str, actor_id: str,
                               connector_id: str, tool_name: str,
                               principal_type: str, principal_id: str,
                               scopes: tuple[str, ...],
                               human_consent_confirmed: bool) -> dict[str, str]:
        """Grant a narrow, explicit tool permission to one user, merchant or agent."""
        if not owner_id or actor_id != owner_id or not human_consent_confirmed:
            raise ConnectorError("Authenticated owner action and explicit human consent are required.")
        if principal_type not in {"user", "merchant", "agent"} or not principal_id:
            raise ConnectorError("Permission principal must be a named user, merchant or agent.")
        if not scopes or not set(scopes).issubset(ALLOWED_SCOPES):
            raise ConnectorError("Permission scopes are outside the MESA allowlist.")
        partition = f"CONNECTOR#{owner_id}"
        server = self.client.get_item(TableName=self.table_name, Key={
            "operation_id": {"S": partition}, "record_key": {"S": f"MCP#{connector_id}"},
        }, ConsistentRead=True).get("Item")
        tool = self.client.get_item(TableName=self.table_name, Key={
            "operation_id": {"S": partition},
            "record_key": {"S": f"MCP_TOOL#{connector_id}#{tool_name}"},
        }, ConsistentRead=True).get("Item")
        if not server or server.get("owner_id", {}).get("S") != owner_id:
            raise ConnectorError("MCP server is not registered to this owner.")
        if server.get("status", {}).get("S") != "DISCOVERED" or not tool:
            raise ConnectorError("Tool must be discovered before it can receive permissions.")
        declared = set(json.loads(tool.get("declared_scopes_json", {}).get("S", "[]")))
        if not set(scopes).issubset(declared):
            raise ConnectorError("Granted permissions cannot exceed the tool's declared scopes.")
        permission_id = f"{connector_id}:{tool_name}:{principal_type}:{principal_id}"
        self.client.put_item(TableName=self.table_name, Item={
            "operation_id": {"S": partition},
            "record_key": {"S": f"MCP_PERMISSION#{permission_id}"},
            "permission_id": {"S": permission_id},
            "connector_id": {"S": connector_id}, "tool_name": {"S": tool_name},
            "owner_id": {"S": owner_id}, "granted_by": {"S": actor_id},
            "principal_type": {"S": principal_type}, "principal_id": {"S": principal_id},
            "scopes_json": {"S": json.dumps(sorted(scopes))},
            "status": {"S": "ACTIVE"}, "human_consent": {"BOOL": True},
            "created_at": {"S": datetime.now(timezone.utc).isoformat()},
            "epistemic_status": {"S": "DECLARED"},
        }, ConditionExpression="attribute_not_exists(operation_id) AND attribute_not_exists(record_key)")
        return {"permission_id": permission_id, "status": "ACTIVE", "execution_authorized": True}

    def tool_permission(self, *, owner_id: str, connector_id: str, tool_name: str,
                        principal_type: str, principal_id: str,
                        required_scopes: tuple[str, ...]) -> bool:
        """Read back exact principal and scope authority; no implicit inheritance."""
        permission_id = f"{connector_id}:{tool_name}:{principal_type}:{principal_id}"
        item = self.client.get_item(TableName=self.table_name, Key={
            "operation_id": {"S": f"CONNECTOR#{owner_id}"},
            "record_key": {"S": f"MCP_PERMISSION#{permission_id}"},
        }, ConsistentRead=True).get("Item")
        if not item or item.get("status", {}).get("S") != "ACTIVE":
            return False
        granted = set(json.loads(item.get("scopes_json", {}).get("S", "[]")))
        return set(required_scopes).issubset(granted)

    def register_discovered_tools(self, *, owner_id: str, connector_id: str,
                                  tools: tuple[MCPTool, ...]) -> dict[str, Any]:
        key = {"operation_id": {"S": f"CONNECTOR#{owner_id}"},
               "record_key": {"S": f"MCP#{connector_id}"}}
        server = self.client.get_item(TableName=self.table_name, Key=key, ConsistentRead=True).get("Item")
        if not server or server.get("owner_id", {}).get("S") != owner_id:
            raise ConnectorError("MCP server is not registered to this owner.")
        if server.get("status", {}).get("S") not in {"PENDING_VERIFICATION", "DISCOVERED"}:
            raise ConnectorError("MCP server is not eligible for tool discovery.")
        allowed = set(json.loads(server.get("requested_scopes_json", {}).get("S", "[]")))
        seen = set()
        for tool in tools:
            _validate_tool(tool)
            if tool.name in seen:
                raise ConnectorError("MCP tool names must be unique within a server.")
            seen.add(tool.name)
            if not set(tool.declared_scopes).issubset(allowed):
                raise ConnectorError("MCP tool requests permissions not approved for this connector.")
        now = datetime.now(timezone.utc).isoformat()
        for tool in tools:
            self.client.put_item(TableName=self.table_name, Item={
                "operation_id": {"S": f"CONNECTOR#{owner_id}"},
                "record_key": {"S": f"MCP_TOOL#{connector_id}#{tool.name}"},
                "connector_id": {"S": connector_id}, "owner_id": {"S": owner_id},
                "tool_name": {"S": tool.name}, "description": {"S": tool.description},
                "input_schema_json": {"S": json.dumps(tool.input_schema, sort_keys=True)},
                "declared_scopes_json": {"S": json.dumps(sorted(tool.declared_scopes))},
                "execution_status": {"S": "NOT_AUTHORIZED"},
                "discovered_at": {"S": now}, "epistemic_status": {"S": "OBSERVED"},
            }, ConditionExpression="attribute_not_exists(operation_id) AND attribute_not_exists(record_key)")
        self.client.update_item(TableName=self.table_name, Key=key,
            UpdateExpression="SET #status = :status, tools_discovered_at = :at",
            ConditionExpression="#status = :pending OR #status = :discovered",
            ExpressionAttributeNames={"#status": "status"},
            ExpressionAttributeValues={":status": {"S": "DISCOVERED"}, ":at": {"S": now},
                                       ":pending": {"S": "PENDING_VERIFICATION"},
                                       ":discovered": {"S": "DISCOVERED"}})
        return {"connector_id": connector_id, "tools_discovered": len(tools),
                "execution_authorized": False, "status": "DISCOVERED"}
