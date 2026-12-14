import json
from unittest.mock import patch

from mesa import product_discovery as discovery


def test_shopify_global_uses_current_catalog_mcp_contract():
    captured = {}
    def fake(url, payload=None, **kwargs):
        captured["url"] = url
        captured["payload"] = payload
        return {"jsonrpc": "2.0", "id": 1, "result": {"content": [{"type": "text", "text": "{\"products\":[]}"}]}}
    with patch.object(discovery, "_json_request", side_effect=fake):
        result = discovery.search_shopify_global("calzones", country="MX")
    assert result["provider"] == "shopify_global_catalog"
    assert captured["url"] == "https://catalog.shopify.com/api/ucp/mcp"
    assert captured["payload"]["params"]["name"] == "search_catalog"
    args = captured["payload"]["params"]["arguments"]
    assert args["catalog"]["query"] == "calzones"
    assert args["catalog"]["filters"]["ships_to"]["country"] == "MX"


def test_woocommerce_store_search_uses_public_store_api_and_normalizes():
    payload = [{
        "id": 12, "name": "Calzón", "permalink": "https://tienda.example/product/c",
        "prices": {"price": "12900", "regular_price": "14900", "currency_code": "MXN", "currency_minor_unit": 2},
        "is_in_stock": True, "stock_status": "instock", "images": [{"src": "https://tienda.example/image.jpg"}]
    }]
    with patch.object(discovery, "_safe_store_base", return_value="https://tienda.example"), patch.object(discovery, "_json_request", return_value=payload):
        result = discovery.search_woocommerce_store("https://tienda.example", "calzones")
    assert result["count"] == 1
    assert result["products"][0]["price_minor"] == "12900"
    assert result["products"][0]["availability"] is True


def test_private_store_hosts_are_rejected():
    for url in ("http://example.com", "https://localhost", "https://127.0.0.1", "https://user:pass@example.com"):
        try:
            discovery._safe_store_base(url)
        except discovery.ProductDiscoveryError:
            continue
        raise AssertionError(f"unsafe URL accepted: {url}")


def test_store_product_url_is_normalized_to_origin():
    with patch.object(discovery.socket, "getaddrinfo", return_value=[(None, None, None, None, ("93.184.216.34", 443))]):
        assert discovery._safe_store_base("https://shop.example/product/calzones/?variant=4") == "https://shop.example"


def test_global_discovery_reports_woocommerce_scope_honestly():
    with patch.object(discovery, "search_shopify_global", return_value={"provider": "shopify_global_catalog"}):
        result = discovery.discover_products(query="calzones")
    assert result["coverage"]["shopify"] == "GLOBAL_CATALOG"
    assert result["coverage"]["woocommerce"] == "NOT_SEARCHED_NO_STORE_URL"
    assert result["purchase_authorized"] is False


def test_woocommerce_preference_matching_uses_only_returned_source_fields():
    payload = [
        {
            "id": 1, "name": "Basic shirt", "permalink": "https://tienda.example/product/basic",
            "prices": {"price": "10000", "currency_code": "MXN", "currency_minor_unit": 2},
            "is_in_stock": True, "stock_status": "instock",
            "attributes": [{"name": "Color", "terms": [{"name": "Black"}]}],
        },
        {
            "id": 2, "name": "Other shirt", "permalink": "https://tienda.example/product/other",
            "prices": {"price": "9000", "currency_code": "MXN", "currency_minor_unit": 2},
            "is_in_stock": True, "stock_status": "instock",
            "attributes": [{"name": "Color", "terms": [{"name": "Blue"}]}],
        },
    ]
    with patch.object(discovery, "_safe_store_base", return_value="https://tienda.example"), patch.object(discovery, "_json_request", return_value=payload):
        result = discovery.search_woocommerce_store(
            "https://tienda.example", "shirt", preferences="black", limit=10
        )
    assert result["products"][0]["preference_evaluation"] == "MATCHED"
    assert result["products"][1]["preference_evaluation"] == "NOT_VERIFIED"


def test_preference_mode_rejects_unknown_values():
    try:
        discovery.discover_products(query="shirt", preference_mode="AUTO")
    except discovery.ProductDiscoveryError:
        pass
    else:
        raise AssertionError("Unknown preference mode was accepted")


def test_required_preferences_exclude_unverified_woocommerce_candidates():
    payload = [
        {
            "id": 1, "name": "Black shirt", "permalink": "https://tienda.example/product/black",
            "prices": {"price": "10000", "currency_code": "MXN", "currency_minor_unit": 2},
            "is_in_stock": True, "stock_status": "instock",
        },
        {
            "id": 2, "name": "Blue shirt", "permalink": "https://tienda.example/product/blue",
            "prices": {"price": "9000", "currency_code": "MXN", "currency_minor_unit": 2},
            "is_in_stock": True, "stock_status": "instock",
        },
    ]
    with patch.object(discovery, "search_shopify_global", return_value={"provider": "shopify_global_catalog"}), \
         patch.object(discovery, "_safe_store_base", return_value="https://tienda.example"), \
         patch.object(discovery, "_json_request", return_value=payload):
        result = discovery.discover_products(
            query="shirt", store_url="https://tienda.example",
            preferences="black", preference_mode="REQUIRED",
        )
    woo = next(entry for entry in result["results"] if entry["provider"] == "woocommerce_store_api")
    assert [product["id"] for product in woo["products"]] == [1]
    assert woo["unverified_candidates_count"] == 1


def test_required_preference_excludes_unverified_shopify_candidates():
    shopify_response = {"provider": "shopify_global_catalog", "result": {
        "content": [{"type": "text", "text": '{"products":[{"title":"Black shirt"}]}'}]
    }}
    original_source_evidence = shopify_response["result"]
    with patch.object(discovery, "search_shopify_global", return_value=shopify_response):
        result = discovery.discover_products(
            query="shirt", preferences="black", preference_mode="REQUIRED"
        )
    shopify = result["results"][0]
    assert shopify["unverified_candidates_excluded"] is True
    assert "result" not in shopify
    assert shopify["source_evidence"] == original_source_evidence
    assert result["declared_preferences"]["evaluation"] == "NOT_VERIFIED"


def test_preference_matching_ignores_urls_and_unrelated_metadata():
    product = {
        "name": "Classic shirt",
        "permalink": "https://shop.example/black-shirt",
        "attributes": [{"name": "Color", "terms": [{"name": "Blue"}]}],
        "stock_status": "instock",
    }
    assert discovery._preference_status(product, "black") == "NOT_VERIFIED"
    assert discovery._preference_status(product, "blue") == "MATCHED"
    assert discovery._preference_status(product, "bl") == "NOT_VERIFIED"


def test_multi_store_search_returns_each_source_and_does_not_authorize_payment():
    def woo(url, query, **kwargs):
        return {"provider": "woocommerce_store_api", "store": url, "products": []}
    with patch.object(discovery, "search_shopify_global", return_value={"provider": "shopify_global_catalog"}), \
         patch.object(discovery, "search_woocommerce_store", side_effect=woo):
        result = discovery.discover_products(query="paper", store_urls=[
            "https://one.example", "https://two.example", "https://one.example"])
    assert result["coverage"]["woocommerce_stores_requested"] == 2
    assert [entry["store"] for entry in result["results"] if entry.get("store")] == [
        "https://one.example", "https://two.example"]
    assert result["payments_authorized"] is False


def test_multi_store_search_rejects_excessive_sources():
    import pytest
    with pytest.raises(discovery.ProductDiscoveryError):
        discovery.discover_products(query="paper", store_urls=[
            "https://one.example", "https://two.example", "https://three.example", "https://four.example"])


def test_shopify_uses_documented_compatibility_profile_and_structured_content():
    response = {"jsonrpc": "2.0", "id": 1, "result": {
        "structuredContent": {"ucp": {"status": "success"}, "products": [{"title": "Cable"}]}
    }}
    with patch.object(discovery, "_json_request", return_value=response) as call:
        result = discovery.search_shopify_global("USB-C charging cable")
    args = call.call_args.args[1]["params"]["arguments"]
    assert args["meta"]["ucp-agent"]["profile"] == "https://shopify.dev/ucp/agent-profiles/examples/2026-08-25/valid-with-capabilities.json"
    assert args["catalog"]["context"] == {"address_country": "MX"}
    assert result["products"] == [{"title": "Cable"}]


def test_required_preference_does_not_expose_unverified_structured_products():
    source = {"provider": "shopify_global_catalog", "products": [{"title": "Cable"}],
              "result": {"structuredContent": {"products": [{"title": "Cable"}]}}}
    with patch.object(discovery, "search_shopify_global", return_value=source):
        result = discovery.discover_products(query="cable", preferences="black", preference_mode="REQUIRED")
    assert "products" not in result["results"][0]
    assert result["results"][0]["unverified_candidates_excluded"] is True


def test_selected_variant_options_not_parent_title_decide_match():
    from mesa.catalog_candidates import shopify_candidates
    source = {"products": [{"title": "Black 2m cable", "options": [{"name": "Color", "values": [{"label": "Black"}]}],
        "variants": [
            {"id": "v1", "options": [{"name": "Color", "label": "Orange"}, {"name": "Length", "label": "1m"}]},
            {"id": "v2", "options": [{"name": "Color", "label": "Black"}, {"name": "Length", "label": "2.0 Meters"}]}
        ]}]}
    results = shopify_candidates(source, "Black, 2 meters")
    assert results[0]["variant_id"] == "v2"
    assert results[0]["preference_evaluation"] == "MATCHED"
    assert results[1]["preference_evaluation"] == "NOT_VERIFIED"
    assert results[0]["codi_status"] == "NOT_VERIFIED"
