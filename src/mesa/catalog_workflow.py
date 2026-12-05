"""Bounded multi-agent catalog assessment using real merchant connector reads.

These role agents are deterministic. They do not use an LLM, do not create offers,
do not reserve inventory, and do not authorize payments. Their executions and
handoffs are persisted as hash-linked operation events.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import uuid4

from mesa.adapters.catalog import CatalogItemObservation, CatalogSnapshot, normalize_shopify_snapshot, normalize_woocommerce_snapshot
from mesa.adapters.shopify import ShopifyAdminClient
from mesa.adapters.woocommerce import WooCommerceClient
from mesa.contracts import EpistemicStatus, OperationEvent
from mesa.event_log import append_dynamodb_event


@dataclass(frozen=True, slots=True)
class BuyerRequest:
    operation_id: str
    buyer_id: str
    item_query: str
    quantity: int
    currency: str
    maximum_unit_price: Decimal | None = None


@dataclass(frozen=True, slots=True)
class OfferEvaluation:
    source_reference: str
    title: str
    price_amount: str | None
    currency: str
    stock_quantity: int | None
    status: str
    reason: str


@dataclass(frozen=True, slots=True)
class AgentExecution:
    execution_id: str
    agent_role: str
    status: str
    input_reference: str
    output_reference: str
    source_references: tuple[str, ...]
    started_at: str
    completed_at: str


@dataclass(frozen=True, slots=True)
class AgentHandoff:
    handoff_id: str
    from_agent: str
    to_agent: str
    operation_id: str
    reason: str
    source_references: tuple[str, ...]
    occurred_at: str


@dataclass(frozen=True, slots=True)
class CatalogAssessment:
    operation_id: str
    status: str
    selected_source_reference: str | None
    evaluations: tuple[OfferEvaluation, ...]
    executions: tuple[AgentExecution, ...]
    handoffs: tuple[AgentHandoff, ...]
    event_hashes: tuple[str, ...]
    epistemic_status: str = "DERIVED"


class AgentInputError(ValueError):
    """A role agent received an incomplete or invalid input."""


def _validate_request(request: BuyerRequest) -> None:
    if not all(value.strip() for value in (request.operation_id, request.buyer_id, request.item_query)):
        raise AgentInputError("Operation, buyer, and requested item are required.")
    if not isinstance(request.quantity, int) or isinstance(request.quantity, bool) or request.quantity <= 0:
        raise AgentInputError("Requested quantity must be a positive integer.")
    if len(request.currency) != 3 or not request.currency.isalpha():
        raise AgentInputError("Request currency must be a three-letter code.")
    if request.maximum_unit_price is not None:
        if not request.maximum_unit_price.is_finite() or request.maximum_unit_price <= 0:
            raise AgentInputError("Maximum unit price must be finite and positive.")


def _matches(item: CatalogItemObservation, query: str) -> bool:
    haystack = f"{item.title} {item.variant_label or ''}".casefold()
    normalized = " ".join(query.casefold().split())
    return normalized in haystack or all(token in haystack for token in normalized.split())


def _evaluate_item(request: BuyerRequest, item: CatalogItemObservation) -> OfferEvaluation:
    title = item.title + (f" — {item.variant_label}" if item.variant_label else "")
    if item.product_status.upper() not in ("ACTIVE", "PUBLISH"):
        return OfferEvaluation(item.source_reference, title, item.price_amount, item.currency,
                               item.stock_quantity, "BLOCKED_NOT_ACTIVE", "Product or parent product is not active.")
    if not item.purchasable:
        return OfferEvaluation(item.source_reference, title, item.price_amount, item.currency,
                               item.stock_quantity, "BLOCKED_NOT_PURCHASABLE", "Provider reports the item is not purchasable.")
    if item.currency.upper() != request.currency.upper():
        return OfferEvaluation(item.source_reference, title, item.price_amount, item.currency,
                               item.stock_quantity, "BLOCKED_CURRENCY_MISMATCH", "Catalog and request currencies differ.")
    if item.price_amount is None:
        return OfferEvaluation(item.source_reference, title, None, item.currency,
                               item.stock_quantity, "BLOCKED_PRICE_MISSING", "Provider did not report a current price.")
    try:
        price = Decimal(item.price_amount)
    except InvalidOperation:
        return OfferEvaluation(item.source_reference, title, item.price_amount, item.currency,
                               item.stock_quantity, "BLOCKED_PRICE_INVALID", "Provider price is not a valid decimal.")
    if not price.is_finite() or price <= 0:
        return OfferEvaluation(item.source_reference, title, item.price_amount, item.currency,
                               item.stock_quantity, "BLOCKED_PRICE_INVALID", "Provider price is not finite and positive.")
    if request.maximum_unit_price is not None and price > request.maximum_unit_price:
        return OfferEvaluation(item.source_reference, title, item.price_amount, item.currency,
                               item.stock_quantity, "BLOCKED_OVER_BUDGET", "Provider price exceeds the buyer's declared limit.")
    if item.availability_signal in ("NOT_AVAILABLE_FOR_SALE", "outofstock"):
        return OfferEvaluation(item.source_reference, title, item.price_amount, item.currency,
                               item.stock_quantity, "BLOCKED_UNAVAILABLE", "Provider reports that the item is unavailable.")
    if item.stock_quantity is None:
        return OfferEvaluation(item.source_reference, title, item.price_amount, item.currency,
                               None, "INVENTORY_UNKNOWN", "Current quantity is not observed; merchant confirmation is required.")
    if item.stock_quantity < request.quantity:
        return OfferEvaluation(item.source_reference, title, item.price_amount, item.currency,
                               item.stock_quantity, "INVENTORY_SHORTFALL_REQUIRES_OWNER_CONFIRMATION",
                               "Observed quantity is below the request; owner must confirm backorder, replenishment, or partial fulfillment.")
    return OfferEvaluation(
        item.source_reference, title, item.price_amount, item.currency,
        item.stock_quantity, "OWNER_CONFIRMATION_REQUIRED",
        "Observed catalog quantity is sufficient, but the merchant must confirm current availability and accept the offer."
    )


def _persist_event(
    *,
    dynamodb: Any,
    table_name: str,
    operation_id: str,
    event_type: str,
    epistemic_status: EpistemicStatus,
    actor_id: str,
    source_reference: str,
    payload: dict[str, Any],
    previous_hash: str | None,
) -> str:
    event = OperationEvent(
        operation_id=operation_id,
        event_type=event_type,
        epistemic_status=epistemic_status,
        actor_id=actor_id,
        source_reference=source_reference,
        occurred_at=datetime.now(timezone.utc),
        payload=payload,
        previous_event_hash=previous_hash,
    )
    result = append_dynamodb_event(
        client=dynamodb,
        table_name=table_name,
        event=event,
        expected_previous_hash=previous_hash,
    )
    return result.event_hash


def run_catalog_assessment(
    *,
    request: BuyerRequest,
    merchant_id: str,
    provider_client: ShopifyAdminClient | WooCommerceClient,
    dynamodb: Any,
    table_name: str,
) -> CatalogAssessment:
    """Execute Request, Supplier, Offer Evaluation, and Coordinator role agents."""
    _validate_request(request)
    started = datetime.now(timezone.utc).isoformat()
    request_ref = f"buyer-request:{request.operation_id}"

    request_execution = AgentExecution(
        execution_id=str(uuid4()),
        agent_role="RequestAgent",
        status="VALIDATED",
        input_reference=request_ref,
        output_reference=f"request-contract:{request.operation_id}",
        source_references=(request_ref,),
        started_at=started,
        completed_at=datetime.now(timezone.utc).isoformat(),
    )

    supplier_started = datetime.now(timezone.utc).isoformat()
    if isinstance(provider_client, ShopifyAdminClient):
        provider_snapshot = provider_client.list_variant_observations()
        catalog = normalize_shopify_snapshot(provider_snapshot, merchant_id=merchant_id)
    elif isinstance(provider_client, WooCommerceClient):
        provider_snapshot = provider_client.list_catalog_observations()
        catalog = normalize_woocommerce_snapshot(provider_snapshot, merchant_id=merchant_id)
    else:
        raise AgentInputError("SupplierAgent received an unsupported commerce adapter.")
    supplier_execution = AgentExecution(
        execution_id=str(uuid4()),
        agent_role="SupplierAgent",
        status="CATALOG_OBSERVED",
        input_reference=f"merchant:{merchant_id}",
        output_reference=f"catalog:{catalog.provider}:{catalog.observed_at}",
        source_references=tuple(item.source_reference for item in catalog.items),
        started_at=supplier_started,
        completed_at=datetime.now(timezone.utc).isoformat(),
    )

    evaluation_started = datetime.now(timezone.utc).isoformat()
    matching_items = [item for item in catalog.items if _matches(item, request.item_query)]
    evaluations = tuple(_evaluate_item(request, item) for item in matching_items)
    evaluation_execution = AgentExecution(
        execution_id=str(uuid4()),
        agent_role="OfferEvaluationAgent",
        status="EVALUATED",
        input_reference=supplier_execution.output_reference,
        output_reference=f"evaluations:{request.operation_id}",
        source_references=tuple(item.source_reference for item in matching_items),
        started_at=evaluation_started,
        completed_at=datetime.now(timezone.utc).isoformat(),
    )

    candidate_priority = {
        "OWNER_CONFIRMATION_REQUIRED": 0,
        "INVENTORY_UNKNOWN": 1,
        "INVENTORY_SHORTFALL_REQUIRES_OWNER_CONFIRMATION": 2,
    }
    candidates = [
        evaluation for evaluation in evaluations
        if evaluation.status in candidate_priority
    ]
    selected = min(
        candidates,
        key=lambda item: (candidate_priority[item.status], Decimal(item.price_amount or "Infinity")),
        default=None,
    )
    if selected is None:
        workflow_status = "NO_MATCH" if not evaluations else "NO_VERIFIED_CANDIDATE"
    elif selected.status == "INVENTORY_UNKNOWN":
        workflow_status = "INVENTORY_CONFIRMATION_REQUIRED"
    elif selected.status == "INVENTORY_SHORTFALL_REQUIRES_OWNER_CONFIRMATION":
        workflow_status = "INVENTORY_SHORTFALL_REVIEW_REQUIRED"
    else:
        workflow_status = "OWNER_CONFIRMATION_REQUIRED"
    coordinator_execution = AgentExecution(
        execution_id=str(uuid4()),
        agent_role="CoordinatorAgent",
        status=workflow_status,
        input_reference=evaluation_execution.output_reference,
        output_reference=f"coordination:{request.operation_id}",
        source_references=tuple(item.source_reference for item in evaluations),
        started_at=datetime.now(timezone.utc).isoformat(),
        completed_at=datetime.now(timezone.utc).isoformat(),
    )

    handoffs = (
        AgentHandoff(str(uuid4()), "RequestAgent", "SupplierAgent", request.operation_id,
                     "Validated buyer request; retrieve current merchant catalog.",
                     (request_ref,), datetime.now(timezone.utc).isoformat()),
        AgentHandoff(str(uuid4()), "SupplierAgent", "OfferEvaluationAgent", request.operation_id,
                     "Transfer provider-observed catalog snapshot for evaluation.",
                     tuple(item.source_reference for item in catalog.items),
                     datetime.now(timezone.utc).isoformat()),
        AgentHandoff(str(uuid4()), "OfferEvaluationAgent", "CoordinatorAgent", request.operation_id,
                     "Transfer evaluated candidates and explicit evidence gaps.",
                     tuple(item.source_reference for item in evaluations),
                     datetime.now(timezone.utc).isoformat()),
    )

    head = dynamodb.get_item(
        TableName=table_name,
        Key={
            "operation_id": {"S": request.operation_id},
            "record_key": {"S": "HEAD"},
        },
        ConsistentRead=True,
    ).get("Item")
    previous = head.get("head_hash", {}).get("S") if head else None
    if head and not previous:
        raise RuntimeError("Operation event head exists without a valid head hash.")
    hashes = []
    catalog_source = f"{catalog.provider}:{catalog.store_reference}"
    events = [
        ("AGENT_EXECUTION", EpistemicStatus.DECLARED, request_ref,
         {"agent_role": "RequestAgent", "execution_id": request_execution.execution_id,
          "status": request_execution.status, "item_query": request.item_query,
          "quantity": request.quantity, "currency": request.currency,
          "maximum_unit_price": str(request.maximum_unit_price) if request.maximum_unit_price is not None else None}),
        ("AGENT_HANDOFF", EpistemicStatus.OBSERVED, request_ref,
         {"from_agent": handoffs[0].from_agent, "to_agent": handoffs[0].to_agent,
          "handoff_id": handoffs[0].handoff_id, "reason": handoffs[0].reason}),
        ("AGENT_EXECUTION", EpistemicStatus.OBSERVED, catalog_source,
         {"agent_role": "SupplierAgent", "execution_id": supplier_execution.execution_id,
          "status": supplier_execution.status, "provider": catalog.provider,
          "items_observed": len(catalog.items),
          "source_reference_count": len(supplier_execution.source_references),
          "source_references": list(supplier_execution.source_references[:50]),
          "references_truncated": len(supplier_execution.source_references) > 50}),
        ("AGENT_HANDOFF", EpistemicStatus.OBSERVED, catalog_source,
         {"from_agent": handoffs[1].from_agent, "to_agent": handoffs[1].to_agent,
          "handoff_id": handoffs[1].handoff_id, "reason": handoffs[1].reason}),
        ("AGENT_EXECUTION", EpistemicStatus.DERIVED, catalog_source,
         {"agent_role": "OfferEvaluationAgent", "execution_id": evaluation_execution.execution_id,
          "status": evaluation_execution.status,
          "evaluation_count": len(evaluations),
          "evaluations": [{"source_reference": item.source_reference, "status": item.status,
                           "reason": item.reason} for item in evaluations[:50]],
          "evaluations_truncated": len(evaluations) > 50}),
        ("AGENT_HANDOFF", EpistemicStatus.OBSERVED, catalog_source,
         {"from_agent": handoffs[2].from_agent, "to_agent": handoffs[2].to_agent,
          "handoff_id": handoffs[2].handoff_id, "reason": handoffs[2].reason}),
        ("AGENT_EXECUTION", EpistemicStatus.DERIVED, catalog_source,
         {"agent_role": "CoordinatorAgent", "execution_id": coordinator_execution.execution_id,
          "status": workflow_status,
          "selected_source_reference": selected.source_reference if selected else None}),
    ]
    for event_type, epistemic, source, payload in events:
        previous = _persist_event(
            dynamodb=dynamodb,
            table_name=table_name,
            operation_id=request.operation_id,
            event_type=event_type,
            epistemic_status=epistemic,
            actor_id=request.buyer_id,
            source_reference=source,
            payload=payload,
            previous_hash=previous,
        )
        hashes.append(previous)

    return CatalogAssessment(
        operation_id=request.operation_id,
        status=workflow_status,
        selected_source_reference=selected.source_reference if selected else None,
        evaluations=evaluations,
        executions=(request_execution, supplier_execution, evaluation_execution, coordinator_execution),
        handoffs=handoffs,
        event_hashes=tuple(hashes),
    )
