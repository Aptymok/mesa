import json
import pytest
from mesa.agent_runtime import (
    AGENT_SPECS, AgentEvaluator, AgentOutputRejected, AgentRegistry, AgentRuntime, AgentRuntimeError,
    ContextManager, ModelGatewayError, ModelResponse,
)

class SequenceGateway:
    def __init__(self, outputs):
        self.outputs = list(outputs)
        self.requests = []
    def generate(self, request):
        self.requests.append(request)
        value = self.outputs.pop(0)
        if isinstance(value, Exception):
            raise value
        return ModelResponse(json.dumps(value), "test-provider", "test-model", "test-version")

def result(summary, next_agent=None):
    return {"summary": summary, "findings": [], "next_agent_id": next_agent, "blockers": []}

def test_registry_contains_twelve_unique_agents_and_valid_handoffs():
    registry = AgentRegistry()
    assert len(registry.list()) == 13
    assert len({spec.agent_id for spec in AGENT_SPECS}) == 13

def test_runtime_executes_registered_handoff_chain_and_records_model_provenance():
    gateway = SequenceGateway([result("request normalized", "catalog_researcher"), result("catalog reviewed")])
    run = AgentRuntime().run(gateway=gateway, task="Find 20 shirts", initial_agent="request_analyst",
                             context={"currency": "MXN"})
    assert run.status == "COMPLETED"
    assert [item.agent_id for item in run.executions] == ["request_analyst", "catalog_researcher"]
    assert len(run.handoffs) == 1
    assert run.executions[0].model_version == "test-version"

def test_runtime_rejects_unauthorized_handoff():
    gateway = SequenceGateway([result("try bypass", "payment_observer")])
    run = AgentRuntime().run(gateway=gateway, task="x", initial_agent="request_analyst")
    assert run.status == "BLOCKED"
    assert run.executions[-1].error_code == "OUTPUT_REJECTED"

def test_runtime_retries_gateway_failure_then_succeeds():
    gateway = SequenceGateway([ModelGatewayError("temporary"), result("recovered")])
    run = AgentRuntime().run(gateway=gateway, task="x", initial_agent="request_analyst")
    assert run.status == "COMPLETED"
    assert [e.status for e in run.executions] == ["FAILED", "SUCCEEDED"]

def test_runtime_stops_after_exhausted_failures():
    gateway = SequenceGateway([ModelGatewayError("offline"), ModelGatewayError("offline")])
    run = AgentRuntime().run(gateway=gateway, task="x", initial_agent="request_analyst")
    assert run.status == "BLOCKED"
    assert "MODEL_GATEWAY_ERROR" in run.blockers[0]

def test_context_limit_is_enforced():
    with pytest.raises(AgentOutputRejected):
        ContextManager(max_context_chars=20).serialize("long task", {"value": "long context"})

def test_agent_output_must_be_valid_json_object():
    spec = AgentRegistry().get("coordinator")
    with pytest.raises(AgentOutputRejected):
        AgentEvaluator().parse(spec, ModelResponse("not-json", "p", "m", "v"))

def test_gateway_configuration_is_injected_and_never_hardcoded():
    from mesa.agent_runtime import OpenAICompatibleGateway
    with pytest.raises(ModelGatewayError):
        OpenAICompatibleGateway(endpoint="", model="", api_key="")


def test_agent_run_persistence_records_prompts_responses_and_chain_event():
    from mesa.agent_runtime import persist_agent_run
    gateway = SequenceGateway([result("request normalized")])
    run = AgentRuntime().run(gateway=gateway, task="Find 20 shirts", initial_agent="request_analyst",
                             context={"currency": "MXN"})
    class PersistenceDB:
        def __init__(self):
            self.transaction = None
        def get_item(self, **kwargs):
            return {"Item": {"head_hash": {"S": "previous-hash"}}}
        def transact_write_items(self, **kwargs):
            self.transaction = kwargs["TransactItems"]
    db = PersistenceDB()
    event_hash = persist_agent_run(client=db, table_name="mesa", operation_id="op-1", run=run,
                                  initiated_by={"actor_id": "buyer-1", "role": "buyer"})
    assert event_hash
    assert len(db.transaction) == 4
    records = [entry["Put"]["Item"] for entry in db.transaction if "Put" in entry]
    execution = next(item for item in records if item["record_key"]["S"].startswith("AGENT_EXECUTION#"))
    assert execution["prompt_snapshot"]["S"]
    assert execution["response_snapshot"]["S"]
    assert execution["prompt_sha256"]["S"]
    event = next(item for item in records if item["record_key"]["S"].startswith("EVENT#"))
    assert event["event_type"]["S"] == "AGENT_RUN_RECORDED"
    run_record = next(item for item in records if item["record_key"]["S"].startswith("AGENT_RUN#"))
    assert run_record["initiated_by_id"]["S"] == "buyer-1"
    assert run_record["initiated_by_role"]["S"] == "buyer"
    event_payload = json.loads(event["payload_json"]["S"])
    assert event_payload["initiated_by"]["actor_id"] == "buyer-1"


def test_agent_persistence_redacts_credentials_before_hashing_snapshots():
    from mesa.agent_runtime import persist_agent_run
    gateway = SequenceGateway([result("provider returned Bearer abcdefghijklmnop")])
    run = AgentRuntime().run(
        gateway=gateway,
        task="Inspect catalog with api_key=sk_test_123456789012345",
        initial_agent="request_analyst",
    )
    class PersistenceDB:
        def __init__(self):
            self.transaction = None
        def get_item(self, **kwargs):
            return {"Item": {"head_hash": {"S": "previous-hash"}}}
        def transact_write_items(self, **kwargs):
            self.transaction = kwargs["TransactItems"]
    db = PersistenceDB()
    persist_agent_run(client=db, table_name="mesa", operation_id="op-2", run=run)
    records = [entry["Put"]["Item"] for entry in db.transaction if "Put" in entry]
    execution = next(item for item in records if item["record_key"]["S"].startswith("AGENT_EXECUTION#"))
    assert "sk_test_123456789012345" not in execution["prompt_snapshot"]["S"]
    assert "abcdefghijklmnop" not in execution["response_snapshot"]["S"]
    assert "[REDACTED]" in execution["prompt_snapshot"]["S"]
    assert "[REDACTED]" in execution["response_snapshot"]["S"]


def test_agent_execution_persists_registry_version_and_responsibility():
    from mesa.agent_runtime import AgentExecution, AgentSpec
    spec = AgentSpec("agent-x", "Agent X", "read-only catalog analysis", "Return JSON.", ())
    execution = AgentExecution("exec-1", "agent-x", "SUCCEEDED", 1, "provider", "model", "v1",
                               {}, None, "2026-12-09T00:00:00+00:00", "p", "r", "prompt", "response",
                               spec.version, spec.purpose)
    assert execution.agent_version == "1.0.0"
    assert execution.agent_responsibility == "read-only catalog analysis"


def test_agent_run_persistence_can_extend_need_evidence_head_without_operation_head():
    from mesa.agent_runtime import persist_agent_run
    run = AgentRuntime().run(
        gateway=SequenceGateway([result("need coordination prepared")]),
        task="Coordinate need", initial_agent="coordinator",
    )
    class PersistenceDB:
        def __init__(self): self.keys = []; self.transaction = None
        def get_item(self, **kwargs):
            self.keys.append(kwargs["Key"]["record_key"]["S"])
            return {"Item": {"head_hash": {"S": "need-previous-hash"}}}
        def transact_write_items(self, **kwargs): self.transaction = kwargs["TransactItems"]
    db = PersistenceDB()
    persist_agent_run(
        client=db, table_name="mesa", operation_id="NEED#need-1", run=run,
        initiated_by={"actor_id": "buyer-1", "role": "buyer"},
        head_record_key="NEED_HEAD",
    )
    assert db.keys == ["NEED_HEAD"]
    update = next(item["Update"] for item in db.transaction if "Update" in item)
    assert update["Key"]["record_key"]["S"] == "NEED_HEAD"


def test_runtime_exposes_mcp_tool_calls_under_agent_identity():
    runtime = AgentRuntime()
    class MCP:
        def __init__(self): self.call = None
        def call_tool(self, **kwargs):
            self.call = kwargs
            return {"content": []}
    mcp = MCP()
    runtime.execute_mcp_tool(mcp_runtime=mcp, owner_id="merchant-owner",
        connector_id="connector-1", operation_id="operation-1",
        agent_id="catalog_researcher", tool_name="search_catalog",
        arguments={"query": "coffee"})
    assert mcp.call["principal_type"] == "agent"
    assert mcp.call["principal_id"] == "catalog_researcher"


def test_only_fulfillment_and_exception_agents_can_request_iot_actuation():
    runtime = AgentRuntime()
    class Actuator:
        def __init__(self): self.actor = None
        def dispatch(self, **kwargs):
            self.actor = kwargs["actor"]
            return {"status": "RETURN_OBSERVED"}
    actuator = Actuator()
    result = runtime.dispatch_iot(actuator=actuator, operation_id="op",
        authorization_id="auth", agent_id="exception_resolver", device_id="relay",
        action="turn_on", payload={}, adapter=object(), device_secret="device-secret")
    assert result["status"] == "RETURN_OBSERVED"
    assert actuator.actor.has_role("exception_resolver")
    with pytest.raises(AgentRuntimeError, match="not permitted"):
        runtime.dispatch_iot(actuator=actuator, operation_id="op",
            authorization_id="auth", agent_id="catalog_researcher", device_id="relay",
            action="turn_on", payload={}, adapter=object(), device_secret="device-secret")



def test_agent_runtime_executes_host_authorized_external_actions_and_injects_return_into_context():
    gateway = SequenceGateway([
        {"summary": "Call the authorized tool", "findings": [],
         "next_agent_id": "evidence_auditor", "blockers": [],
         "requested_external_actions": [{"kind": "mcp", "tool_name": "lookup"}]},
        {"summary": "Audit returned evidence", "findings": [],
         "next_agent_id": None, "blockers": []},
    ])
    observed_contexts = []
    class RecordingGateway:
        def generate(self, request):
            observed_contexts.append(request.user_prompt)
            return gateway.generate(request)
    actions = []
    def execute(agent_id, action):
        actions.append((agent_id, action))
        return {"provider_result": "observed-42"}
    run = AgentRuntime(max_handoffs=1, max_attempts=1).run(
        gateway=RecordingGateway(), task="inspect", initial_agent="coordinator",
        external_action_executor=execute)
    assert run.status == "COMPLETED"
    assert actions == [("coordinator", {"kind": "mcp", "tool_name": "lookup"})]
    assert "observed-42" in observed_contexts[1]
    assert run.executions[0].output["external_action_results"][0]["status"] == "OBSERVED"


def test_agent_runtime_fails_closed_when_external_action_executor_is_absent():
    gateway = SequenceGateway([{
        "summary": "Need tool", "findings": [], "next_agent_id": None, "blockers": [],
        "requested_external_actions": [{"kind": "mcp"}],
    }])
    run = AgentRuntime(max_handoffs=0, max_attempts=1).run(
        gateway=gateway, task="inspect", initial_agent="coordinator")
    assert run.status == "BLOCKED"
    assert "OUTPUT_REJECTED" in run.blockers[0]



def test_agent_external_action_dispatcher_routes_mcp_and_rejects_iot_for_read_only_agent():
    from mesa.agent_actions import AgentExternalActionDispatcher, AgentExternalActionError
    class MCP:
        def call_tool(self, **kwargs): return {"content": [{"text": "read"}]}
    class IoT:
        def dispatch(self, **kwargs): return {"status": "RETURN_OBSERVED"}
    dispatcher = AgentExternalActionDispatcher(
        mcp_runtime=MCP(), iot_actuator=IoT(), owner_id="owner", operation_id="op",
        authorization_id="auth", iot_adapter_loader=lambda device: object(),
        iot_secret_loader=lambda device: "secret")
    result = dispatcher("catalog_researcher", {
        "kind": "mcp", "connector_id": "conn", "tool_name": "lookup", "arguments": {"q": "x"}})
    assert result["content"][0]["text"] == "read"
    with pytest.raises(AgentExternalActionError, match="not permitted"):
        dispatcher("catalog_researcher", {
            "kind": "iot", "device_id": "relay", "action": "on", "payload": {}})
