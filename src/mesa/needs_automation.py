"""Evidence-backed coordination of a human-owned need through the existing agent runtime.

This layer can analyze a need and prepare next actions. It cannot create supplier
facts, confirm offers, authorize payments, or execute fulfillment.
"""
from __future__ import annotations

import json
from typing import Any

from mesa.agent_runtime import AgentRuntime, OpenAICompatibleGateway, persist_agent_run
from mesa.needs import _assert_need_owner


class NeedAutomationError(RuntimeError):
    pass


def coordinate_need(
    *, client: Any, table_name: str, secrets_client: Any,
    model_gateway_secret_arn: str, need_id: str, actor: Any,
) -> dict[str, Any]:
    partition = f"NEED#{need_id}"
    state = client.get_item(
        TableName=table_name,
        Key={"operation_id": {"S": partition}, "record_key": {"S": "NEED_STATE"}},
        ConsistentRead=True,
    ).get("Item")
    if not state:
        raise NeedAutomationError("Need was not found.")
    try:
        _assert_need_owner(state, actor)
    except ValueError as exc:
        raise NeedAutomationError("Only the authenticated owner with the original role and organization may coordinate this need.") from exc
    if state.get("need_status", {}).get("S") != "OPEN":
        raise NeedAutomationError("Only an open need can be coordinated.")
    if not model_gateway_secret_arn:
        raise NeedAutomationError("Model gateway credentials are not configured.")
    secret = secrets_client.get_secret_value(SecretId=model_gateway_secret_arn).get("SecretString")
    if not isinstance(secret, str) or not secret:
        raise NeedAutomationError("Model gateway credentials are missing.")
    try:
        config = json.loads(secret)
        gateway = OpenAICompatibleGateway(
            endpoint=config["endpoint"], model=config["model"], api_key=config["api_key"]
        )
    except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
        raise NeedAutomationError("Model gateway configuration is invalid.") from exc

    criticality = state.get("criticality", {}).get("S", "NOT_REPORTED")
    context = {
        "need": {
            "need_id": need_id,
            "description": state.get("description", {}).get("S", ""),
            "quantity": state.get("quantity", {}).get("N", ""),
            "unit": state.get("unit", {}).get("S", ""),
            "criticality": criticality,
            "currency": state.get("currency", {}).get("S", "NOT_DECLARED"),
            "maximum_unit_price": state.get("maximum_unit_price", {}).get("S", "NOT_DECLARED"),
            "needed_by": state.get("needed_by", {}).get("S", "NOT_DECLARED"),
            "search_status": state.get("search_status", {}).get("S", "NOT_REPORTED"),
            "search_deadline_at": state.get("search_deadline_at", {}).get("S", "NOT_APPLICABLE"),
        },
        "available_evidence": {
            "registered_supplier_catalogs": [],
            "observed_offers": [],
            "payment_authorization": "NOT_GRANTED",
            "payment": "NOT_OBSERVED",
            "fulfillment": "NOT_STARTED",
        },
        "constraints": [
            "No supplier catalog or offer has been supplied to this run.",
            "Do not claim supplier discovery, price, stock, payment, or fulfillment occurred.",
            "Return a prioritized plan and exact missing evidence.",
            "RED means a ten-minute search window; ORANGE means expedited human coordination; YELLOW means scheduled coordination.",
            "Do not grant authority, create orders, authorize payments, or execute fulfillment.",
        ],
    }
    task = (
        "Coordinate the next evidence-backed steps for this human-declared need. "
        "Assess the criticality, identify missing inputs, propose supplier discovery "
        "using only connected and consented sources when they become available, "
        "prepare an explicit human offer-review and authorization checklist, and "
        "describe payment reconciliation and fulfillment prerequisites. "
        "Do not state that any external search or action happened."
    )
    run = AgentRuntime(max_handoffs=4, max_attempts=2).run(
        gateway=gateway, task=task, initial_agent="coordinator", context=context
    )
    event_hash = persist_agent_run(
        client=client, table_name=table_name, operation_id=partition, run=run,
        initiated_by={"actor_id": actor.actor_id, "role": actor.role,
                      "identity_provider": actor.identity_provider},
        head_record_key="NEED_HEAD",
    )
    return {
        "need_id": need_id, "run_id": run.run_id, "run_status": run.status,
        "final_output": dict(run.final_output), "blockers": list(run.blockers),
        "execution_count": len(run.executions), "handoff_count": len(run.handoffs),
        "event_hash": event_hash, "epistemic_status": "INFERRED",
        "supplier_search_performed": False, "offer_created": False,
        "payment_authorized": False, "fulfillment_started": False,
        "next_gate": "REAL_SUPPLIER_CONNECTOR_AND_MERCHANT_CATALOG_CONSENT",
    }
