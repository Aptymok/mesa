from types import SimpleNamespace

from mesa.adapters.catalog import (
    normalize_shopify_snapshot,
    normalize_woocommerce_snapshot,
)


def test_shopify_normalization_preserves_unknown_inventory():
    variant = SimpleNamespace(
        product_id="gid://shopify/Product/2",
        variant_id="gid://shopify/ProductVariant/1",
        product_title="Quesadilla",
        product_status="ACTIVE",
        variant_title="Default",
        sku=None,
        price_amount="125.00",
        currency="MXN",
        aggregate_sellable_quantity=None,
        inventory_tracked=False,
        available_for_sale=True,
        location_quantities=(),
        source_reference="gid://shopify/ProductVariant/1",
        updated_at="2026-12-05T19:00:00Z",
        observed_at="2026-12-05T19:00:00+00:00",
        epistemic_status="OBSERVED",
    )
    snapshot = SimpleNamespace(
        shop_domain="merchant.myshopify.com",
        observed_at="2026-12-05T19:00:00+00:00",
        variants=(variant,),
    )
    normalized = normalize_shopify_snapshot(snapshot, merchant_id="merchant-1")
    assert normalized.items[0].stock_quantity is None
    assert normalized.items[0].stock_tracking is False
    assert normalized.items[0].availability_signal == "AVAILABLE_FOR_SALE"


def test_woocommerce_normalization_keeps_parent_stock_semantics():
    variant = SimpleNamespace(
        product_id=22,
        variation_id=723,
        product_name="Quesadilla",
        variant_label="Size: Grande",
        sku="QUES-GDE",
        price_amount="140.00",
        currency="MXN",
        product_status="publish",
        variant_status="publish",
        stock_status="instock",
        stock_quantity=None,
        manage_stock="parent",
        purchasable=True,
        permalink=None,
        updated_at="2026-12-05T18:58:00",
        source_reference="woocommerce:product:22:variation:723",
        observed_at="2026-12-05T19:00:00+00:00",
        epistemic_status="OBSERVED",
    )
    snapshot = SimpleNamespace(
        store_url="https://store.example",
        observed_at="2026-12-05T19:00:00+00:00",
        variants=(variant,),
    )
    normalized = normalize_woocommerce_snapshot(snapshot, merchant_id="merchant-1")
    assert normalized.items[0].stock_tracking == "parent"
    assert normalized.items[0].stock_quantity is None
    assert normalized.items[0].external_variant_id == "723"
