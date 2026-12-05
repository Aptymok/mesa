from decimal import Decimal

import pytest

from mesa.adapters.shopify import ShopifyApiError, _parse_variant


def variant_node():
    return {
        "id": "gid://shopify/ProductVariant/1",
        "title": "Default",
        "sku": None,
        "price": {"amount": "125.00", "currencyCode": "MXN"},
        "inventoryQuantity": None,
        "availableForSale": True,
        "updatedAt": "2026-12-05T19:00:00Z",
        "product": {
            "id": "gid://shopify/Product/2",
            "title": "Quesadilla",
            "status": "ACTIVE",
        },
        "inventoryItem": {
            "tracked": False,
            "inventoryLevels": {"edges": [], "pageInfo": {"hasNextPage": False}},
        },
    }


def test_untracked_inventory_remains_unknown_not_zero():
    observed = _parse_variant(variant_node(), "2026-12-05T19:00:00+00:00")
    assert observed.inventory_tracked is False
    assert observed.aggregate_sellable_quantity is None
    assert observed.location_quantities == ()
    assert observed.available_for_sale is True


def test_malformed_inventory_quantity_is_rejected():
    node = variant_node()
    node["inventoryQuantity"] = "unknown"
    with pytest.raises(ShopifyApiError):
        _parse_variant(node, "2026-12-05T19:00:00+00:00")


def test_location_quantity_is_preserved_per_location():
    node = variant_node()
    node["inventoryItem"] = {
        "tracked": True,
        "inventoryLevels": {
            "edges": [{
                "node": {
                    "isActive": True,
                    "updatedAt": "2026-12-05T18:59:00Z",
                    "location": {"id": "gid://shopify/Location/3", "name": "Store"},
                    "quantities": [{"name": "available", "quantity": 4}],
                }
            }],
            "pageInfo": {"hasNextPage": False},
        },
    }
    observed = _parse_variant(node, "2026-12-05T19:00:00+00:00")
    assert observed.inventory_tracked is True
    assert observed.location_quantities[0].available_quantity == 4
    assert observed.location_quantities[0].location_name == "Store"
