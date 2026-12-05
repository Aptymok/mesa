import pytest

from mesa.adapters.woocommerce import (
    WooCommerceApiError,
    _parse_product,
    _parse_variation,
)


def simple_product():
    return {
        "id": 22,
        "name": "Quesadilla",
        "type": "simple",
        "status": "publish",
        "price": "125.00",
        "sku": "",
        "permalink": "https://store.example/product/quesadilla/",
        "date_modified_gmt": "2026-12-05T19:00:00",
        "manage_stock": False,
        "stock_quantity": None,
        "stock_status": "instock",
        "purchasable": True,
    }


def test_unmanaged_stock_remains_unknown():
    result = _parse_product(simple_product(), "MXN", "2026-12-05T19:00:00+00:00")
    assert result.stock_quantity is None
    assert result.manage_stock is False
    assert result.stock_status == "instock"
    assert result.currency == "MXN"


def test_variation_parent_stock_management_is_preserved():
    variation = {
        "id": 723,
        "status": "publish",
        "price": "140.00",
        "sku": "QUES-GDE",
        "manage_stock": "parent",
        "stock_quantity": None,
        "stock_status": "instock",
        "purchasable": True,
        "attributes": [{"name": "Size", "option": "Grande"}],
        "date_modified_gmt": "2026-12-05T18:58:00",
    }
    result = _parse_variation(
        variation,
        product_id=22,
        product_name="Quesadilla",
        product_permalink=None,
        product_status="publish",
        currency="MXN",
        observed_at="2026-12-05T19:00:00+00:00",
    )
    assert result.manage_stock == "parent"
    assert result.stock_quantity is None
    assert result.variant_label == "Size: Grande"


def test_invalid_stock_quantity_is_rejected():
    product = simple_product()
    product["stock_quantity"] = "unknown"
    with pytest.raises(WooCommerceApiError):
        _parse_product(product, "MXN", "2026-12-05T19:00:00+00:00")
