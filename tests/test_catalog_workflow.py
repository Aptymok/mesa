from dataclasses import replace
from decimal import Decimal

from mesa.adapters.catalog import CatalogItemObservation
from mesa.catalog_workflow import BuyerRequest, _evaluate_item, _validate_request, AgentInputError


def item(*, stock_quantity, purchasable=True, price="125.00", currency="MXN"):
    return CatalogItemObservation(
        merchant_id="merchant-1",
        provider="shopify",
        external_product_id="product-1",
        external_variant_id="variant-1",
        title="Quesadilla",
        variant_label="Grande",
        sku="QG-1",
        price_amount=price,
        currency=currency,
        product_status="ACTIVE",
        variant_status=None,
        availability_signal="AVAILABLE_FOR_SALE",
        purchasable=purchasable,
        stock_quantity=stock_quantity,
        stock_tracking=True,
        locations=(),
        source_reference="gid://shopify/ProductVariant/1",
        updated_at="2026-12-05T19:00:00Z",
        observed_at="2026-12-05T19:00:00+00:00",
    )


def request():
    return BuyerRequest(
        operation_id="operation-1",
        buyer_id="buyer-1",
        item_query="quesadilla grande",
        quantity=2,
        currency="MXN",
        maximum_unit_price=Decimal("150.00"),
    )


def test_unknown_inventory_never_becomes_a_confirmed_offer():
    result = _evaluate_item(request(), item(stock_quantity=None))
    assert result.status == "INVENTORY_UNKNOWN"
    assert result.stock_quantity is None


def test_observed_stock_still_requires_merchant_confirmation():
    result = _evaluate_item(request(), item(stock_quantity=3))
    assert result.status == "OWNER_CONFIRMATION_REQUIRED"


def test_insufficient_observed_stock_requires_owner_review_not_automatic_rejection():
    result = _evaluate_item(request(), item(stock_quantity=1))
    assert result.status == "INVENTORY_SHORTFALL_REQUIRES_OWNER_CONFIRMATION"


def test_invalid_request_is_rejected():
    invalid = BuyerRequest("operation-1", "buyer-1", "quesadilla", 0, "MXN")
    try:
        _validate_request(invalid)
    except AgentInputError:
        return
    raise AssertionError("Zero quantity must be rejected.")


def test_unknown_provider_availability_is_not_treated_as_available():
    candidate = replace(item(stock_quantity=4), availability_signal="UNRECOGNIZED")
    result = _evaluate_item(request(), candidate)
    assert result.status == "BLOCKED_AVAILABILITY_UNKNOWN"


def test_unpublished_variation_is_not_selected():
    candidate = replace(item(stock_quantity=4), variant_status="private")
    result = _evaluate_item(request(), candidate)
    assert result.status == "BLOCKED_NOT_ACTIVE"



def test_catalog_observation_freshness_expires_and_requests_refresh():
    from datetime import datetime, timezone, timedelta
    from mesa.catalog_workflow import catalog_observation_freshness
    now = datetime(2026, 12, 10, tzinfo=timezone.utc)
    recent = catalog_observation_freshness((now - timedelta(minutes=2)).isoformat(), now=now)
    stale = catalog_observation_freshness((now - timedelta(minutes=20)).isoformat(), now=now)
    assert recent["freshness_status"] == "FRESH"
    assert stale["freshness_status"] == "STALE"
    assert stale["refresh_required"] is True
