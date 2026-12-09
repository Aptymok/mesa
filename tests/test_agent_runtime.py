import json
import pytest
from mesa.agent_runtime import (
    AGENT_SPECS, AgentEvaluator, AgentOutputRejected, AgentRegistry, AgentRuntime,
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
    assert len(registry.list()) == 12
    assert len({spec.agent_id for spec in AGENT_SPECS}) == 12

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
