"""Host-side dispatcher for bounded agent-requested MCP and IoT actions."""
from __future__ import annotations

from typing import Any, Mapping


class AgentExternalActionError(RuntimeError):
    pass


class AgentExternalActionDispatcher:
    """Connect AgentRuntime.run's external_action_executor hook to existing runtimes."""

    def __init__(self, *, mcp_runtime: Any, iot_actuator: Any,
                 owner_id: str, operation_id: str, authorization_id: str,
                 iot_adapter_loader: Any, iot_secret_loader: Any):
        self.mcp = mcp_runtime
        self.iot = iot_actuator
        self.owner_id = owner_id
        self.operation_id = operation_id
        self.authorization_id = authorization_id
        self.iot_adapter_loader = iot_adapter_loader
        self.iot_secret_loader = iot_secret_loader

    def __call__(self, agent_id: str, action: Mapping[str, Any]) -> Mapping[str, Any]:
        kind = action.get("kind")
        if kind == "mcp":
            connector_id = action.get("connector_id")
            tool_name = action.get("tool_name")
            arguments = action.get("arguments", {})
            if not isinstance(connector_id, str) or not connector_id or not isinstance(tool_name, str) or not tool_name:
                raise AgentExternalActionError("MCP action requires connector_id and tool_name.")
            if not isinstance(arguments, dict):
                raise AgentExternalActionError("MCP tool arguments must be an object.")
            return self.mcp.call_tool(
                owner_id=self.owner_id, connector_id=connector_id,
                operation_id=self.operation_id, tool_name=tool_name,
                principal_type="agent", principal_id=agent_id,
                required_scopes=(), arguments=arguments,
            )
        if kind == "iot":
            if agent_id not in {"fulfillment_executor", "exception_resolver"}:
                raise AgentExternalActionError("This agent is not permitted to request IoT actuation.")
            device_id, device_action = action.get("device_id"), action.get("action")
            payload = action.get("payload", {})
            if not isinstance(device_id, str) or not device_id or not isinstance(device_action, str) or not device_action:
                raise AgentExternalActionError("IoT action requires device_id and action.")
            if not isinstance(payload, dict):
                raise AgentExternalActionError("IoT action payload must be an object.")
            from mesa.agent_runtime import AgentRuntime
            return AgentRuntime().dispatch_iot(
                actuator=self.iot, operation_id=self.operation_id,
                authorization_id=self.authorization_id, agent_id=agent_id,
                device_id=device_id, action=device_action, payload=payload,
                adapter=self.iot_adapter_loader(device_id),
                device_secret=self.iot_secret_loader(device_id),
            )
        raise AgentExternalActionError("Unsupported external action kind.")
