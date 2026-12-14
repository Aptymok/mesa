"""Read-only cross-merchant Shopify and public WooCommerce product discovery.

Shopify uses its current Global Catalog MCP endpoint. WooCommerce uses the
unauthenticated Store API for a specific public store URL. No cart, checkout,
order, payment, or inventory mutation is performed here.
"""
from __future__ import annotations

import json
from mesa.catalog_candidates import shopify_candidates
from concurrent.futures import ThreadPoolExecutor
import ipaddress
import re
import socket
from datetime import datetime, timezone
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit, urlunsplit
from urllib.request import Request, urlopen
from typing import Any, Mapping

SHOPIFY_MCP_URL = "https://catalog.shopify.com/api/ucp/mcp"
# Shopify documents this hosted compatibility profile for read-only catalog calls.
SHOPIFY_AGENT_PROFILE = "https://shopify.dev/ucp/agent-profiles/examples/2026-08-25/valid-with-capabilities.json"
SHOPIFY_TIMEOUT = 20
WOO_TIMEOUT = 15


class ProductDiscoveryError(RuntimeError):
    pass


def _json_request(url: str, payload: Mapping[str, Any] | None = None, *, timeout: int = 15) -> Any:
    body = None if payload is None else json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    headers = {"Accept": "application/json", "User-Agent": "MESA-Product-Discovery/1.0"}
    if body is not None:
        headers["Content-Type"] = "application/json"
    request = Request(url, data=body, headers=headers, method="POST" if body is not None else "GET")
    try:
        with urlopen(request, timeout=timeout) as response:
            raw = response.read(2_000_001)
            if len(raw) > 2_000_000:
                raise ProductDiscoveryError("Product source response exceeded the size limit.")
            return json.loads(raw.decode("utf-8"))
    except HTTPError as exc:
        raise ProductDiscoveryError(f"Product source returned HTTP {exc.code}.") from exc
    except (URLError, TimeoutError, OSError) as exc:
        raise ProductDiscoveryError("Product source could not be reached.") from exc
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ProductDiscoveryError("Product source returned invalid JSON.") from exc


def _safe_store_base(value: str) -> str:
    if not isinstance(value, str) or len(value) > 2048:
        raise ProductDiscoveryError("A valid public store URL is required for WooCommerce search.")
    parts = urlsplit(value.strip())
    if parts.scheme != "https" or not parts.hostname or parts.username or parts.password:
        raise ProductDiscoveryError("Store URL must be an HTTPS public address.")
    if parts.port not in (None, 443):
        raise ProductDiscoveryError("Custom store URL ports are not supported.")
    host = parts.hostname.lower().rstrip(".")
    if host in {"localhost", "localhost.localdomain"} or host.endswith(".localhost") or host.endswith(".local"):
        raise ProductDiscoveryError("Private network addresses are not accepted.")
    try:
        ip = ipaddress.ip_address(host)
        if not ip.is_global:
            raise ProductDiscoveryError("Private network addresses are not accepted.")
    except ValueError:
        try:
            addresses = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
        except OSError as exc:
            raise ProductDiscoveryError("Store domain could not be resolved.") from exc
        if not addresses:
            raise ProductDiscoveryError("Store domain could not be resolved.")
        for address in addresses:
            if not ipaddress.ip_address(address[4][0]).is_global:
                raise ProductDiscoveryError("Store domain resolves to a non-public address.")
    return urlunsplit(("https", host, "", "", ""))


def _shopify_call(name: str, arguments: Mapping[str, Any], request_id: int) -> Any:
    payload = {
        "jsonrpc": "2.0",
        "id": request_id,
        "method": "tools/call",
        "params": {
            "name": name,
            "arguments": {
                "meta": {"ucp-agent": {"profile": SHOPIFY_AGENT_PROFILE}},
                **dict(arguments),
            },
        },
    }
    response = _json_request(SHOPIFY_MCP_URL, payload, timeout=SHOPIFY_TIMEOUT)
    if not isinstance(response, dict):
        raise ProductDiscoveryError("Shopify Global Catalog returned a malformed MCP response.")
    if response.get("error"):
        raise ProductDiscoveryError("Shopify Global Catalog rejected the search request.")
    result = response.get("result")
    if not isinstance(result, dict):
        raise ProductDiscoveryError("Shopify Global Catalog returned no result.")
    if result.get("isError"):
        raise ProductDiscoveryError("Shopify Global Catalog reported a search error.")
    return result


def search_shopify_global(query: str, *, country: str = "MX", limit: int = 10) -> dict[str, Any]:
    if not isinstance(query, str) or not query.strip() or len(query) > 240:
        raise ProductDiscoveryError("Search text must contain between 1 and 240 characters.")
    if not re.fullmatch(r"[A-Z]{2}", country):
        raise ProductDiscoveryError("Country must be a two-letter ISO code.")
    limit = max(1, min(int(limit), 50))
    result = _shopify_call("search_catalog", {
        "catalog": {
            "query": query.strip(),
            "view": "compact",
            "filters": {"available": True, "ships_to": {"country": country}},
            "context": {"address_country": country},
            "pagination": {"limit": limit},
        }
    }, 1)
    structured = result.get("structuredContent")
    if isinstance(structured, dict) and isinstance(structured.get("products"), list):
        # Keep the canonical MCP envelope while exposing the provider product list.
        products = structured["products"]
    else:
        products = None
    return {
        "provider": "shopify_global_catalog",
        "status": "OBSERVED",
        "observed_at": datetime.now(timezone.utc).isoformat(),
        "result": result,
        **({"products": products} if products is not None else {}),
        "source": SHOPIFY_MCP_URL,
        "agent_profile": SHOPIFY_AGENT_PROFILE,
    }


def _preference_terms(preferences: str | None) -> list[str]:
    if not isinstance(preferences, str) or not preferences.strip():
        return []
    return [part.strip().casefold() for part in re.split(r"[,;]", preferences) if part.strip()]


def _preference_status(source_product: Mapping[str, Any], preferences: str | None) -> str:
    terms = _preference_terms(preferences)
    if not terms:
        return "NOT_APPLICABLE"
    # Only customer-facing product attributes count. URLs, IDs, stock flags and
    # unrelated metadata cannot accidentally satisfy a preference.
    fields: list[str] = []
    for key in ("name", "description", "short_description", "sku", "brand"):
        value = source_product.get(key)
        if isinstance(value, str):
            fields.append(re.sub(r"<[^>]*>", " ", value))
    for key in ("attributes", "categories", "brands"):
        values = source_product.get(key)
        if not isinstance(values, list):
            continue
        for item in values:
            if isinstance(item, str):
                fields.append(item)
            elif isinstance(item, dict):
                for field in ("name", "slug", "option"):
                    value = item.get(field)
                    if isinstance(value, str):
                        fields.append(value)
                for field in ("terms", "options"):
                    terms_value = item.get(field)
                    if isinstance(terms_value, list):
                        fields.extend(value for value in terms_value if isinstance(value, str))
                        fields.extend(
                            value.get("name", "") for value in terms_value
                            if isinstance(value, dict) and isinstance(value.get("name"), str)
                        )
    source_text = " ".join(fields).casefold()
    return "MATCHED" if all(
        re.search(r"(?<!\w)" + re.escape(term) + r"(?!\w)", source_text)
        for term in terms
    ) else "NOT_VERIFIED"


def search_woocommerce_store(store_url: str, query: str, *, limit: int = 10,
                             preferences: str | None = None) -> dict[str, Any]:
    if not isinstance(query, str) or not query.strip() or len(query) > 240:
        raise ProductDiscoveryError("Search text must contain between 1 and 240 characters.")
    base = _safe_store_base(store_url)
    limit = max(1, min(int(limit), 100))
    endpoint = base + "/wp-json/wc/store/v1/products?" + urlencode({
        "search": query.strip(), "per_page": limit, "catalog_visibility": "search"
    })
    payload = _json_request(endpoint, timeout=WOO_TIMEOUT)
    if not isinstance(payload, list):
        raise ProductDiscoveryError("WooCommerce Store API returned an unexpected response.")
    products = []
    for item in payload:
        if not isinstance(item, dict):
            continue
        prices = item.get("prices") if isinstance(item.get("prices"), dict) else {}
        images = item.get("images") if isinstance(item.get("images"), list) else []
        products.append({
            "id": item.get("id"),
            "name": item.get("name"),
            "permalink": item.get("permalink"),
            "price_minor": prices.get("price"),
            "regular_price_minor": prices.get("regular_price"),
            "currency_code": prices.get("currency_code"),
            "currency_minor_unit": prices.get("currency_minor_unit"),
            "availability": item.get("is_in_stock"),
            "stock_status": item.get("stock_status"),
            "images": [image.get("src") for image in images if isinstance(image, dict) and isinstance(image.get("src"), str)],
            "attributes": item.get("attributes", []) if isinstance(item.get("attributes"), list) else [],
            "categories": item.get("categories", []) if isinstance(item.get("categories"), list) else [],
            "preference_evaluation": _preference_status(item, preferences),
            "epistemic_status": "OBSERVED",
        })
    return {
        "provider": "woocommerce_store_api",
        "store": base,
        "status": "OBSERVED",
        "observed_at": datetime.now(timezone.utc).isoformat(),
        "count": len(products),
        "products": products,
        "source": endpoint,
    }


def discover_products(*, query: str, store_url: str | None = None, store_urls: list[str] | None = None, country: str = "MX", limit: int = 10,
                     preferences: str | None = None, preference_mode: str = "PREFERRED") -> dict[str, Any]:
    """Search global Shopify inventory and, when supplied, a specific WooCommerce store."""
    if not isinstance(query, str) or not query.strip() or len(query) > 240:
        raise ProductDiscoveryError("Search text must contain between 1 and 240 characters.")
    if preferences is not None and (not isinstance(preferences, str) or not preferences.strip() or len(preferences) > 240):
        raise ProductDiscoveryError("Preferences must contain between 1 and 240 characters.")
    if preference_mode not in {"REQUIRED", "PREFERRED"}:
        raise ProductDiscoveryError("preference_mode must be REQUIRED or PREFERRED.")
    results: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []
    if store_urls is not None and (not isinstance(store_urls, list) or any(
        not isinstance(url, str) or not url.strip() or len(url) > 2048 for url in store_urls
    )):
        raise ProductDiscoveryError("Store URLs must be a list of nonempty HTTPS addresses.")
    if store_url is not None and (not isinstance(store_url, str) or len(store_url) > 2048):
        raise ProductDiscoveryError("Store URL must be an HTTPS address.")
    urls = list(dict.fromkeys([url.strip() for url in ([store_url] if store_url else []) + (store_urls or [])]))
    if len(urls) > 3:
        raise ProductDiscoveryError("Search at most three explicit WooCommerce stores per request.")
    # Independent source reads run concurrently to stay within the API integration window.
    with ThreadPoolExecutor(max_workers=1 + len(urls)) as pool:
        jobs = [("shopify_global_catalog", None, pool.submit(search_shopify_global, query, country=country, limit=limit))]
        jobs.extend(("woocommerce_store_api", url, pool.submit(
            search_woocommerce_store, url, query, limit=limit, preferences=preferences)) for url in urls)
        for provider, url, job in jobs:
            try:
                results.append(job.result())
            except (ProductDiscoveryError, ValueError) as exc:
                error = {"provider": provider, "error": str(exc)}
                if url:
                    error["store"] = url
                errors.append(error)
    # Required preferences are eligibility constraints across providers. WooCommerce
    # has structured product attributes; Shopify's current MCP response is not yet
    # normalized into comparable product records, so its candidates cannot qualify.
    for entry in results:
        if entry.get("provider") == "woocommerce_store_api":
            entry["products"].sort(key=lambda product: product.get("preference_evaluation") != "MATCHED")
            if preference_mode == "REQUIRED" and _preference_terms(preferences):
                candidates = entry["products"]
                entry["unverified_candidates_count"] = sum(
                    product.get("preference_evaluation") != "MATCHED" for product in candidates
                )
                entry["products"] = [
                    product for product in candidates
                    if product.get("preference_evaluation") == "MATCHED"
                ]
        elif entry.get("provider") == "shopify_global_catalog":
            candidates = shopify_candidates(entry, preferences)
            entry["candidates"] = candidates
            if _preference_terms(preferences):
                entry["preference_evaluation"] = "MATCHED" if any(x["preference_evaluation"] == "MATCHED" for x in candidates) else "PARTIAL" if any(x["matched_preferences"] for x in candidates) else "NOT_VERIFIED"
                if preference_mode == "REQUIRED":
                    entry["candidates"] = [x for x in candidates if x["preference_evaluation"] == "MATCHED"]
                    entry["unverified_candidates_excluded"] = not bool(entry["candidates"])
                    entry["source_evidence"] = entry.pop("result", None)
                    entry.pop("products", None)
    return {
        "query": query.strip() if isinstance(query, str) else "",
        "declared_preferences": {
            "value": preferences.strip() if isinstance(preferences, str) else "",
            "mode": preference_mode,
            "evaluation": (
                "NOT_APPLICABLE" if not _preference_terms(preferences)
                else "PARTIALLY_VERIFIED" if (
                    any(product.get("preference_evaluation") == "MATCHED"
                        for entry in results if entry.get("provider") == "woocommerce_store_api"
                        for product in entry.get("products", []))
                    and any(entry.get("provider") == "shopify_global_catalog" for entry in results)
                )
                else "SOURCE_MATCHES_FOUND" if any(
                    product.get("preference_evaluation") == "MATCHED"
                    for entry in results if entry.get("provider") == "woocommerce_store_api"
                    for product in entry.get("products", [])
                )
                else "NOT_VERIFIED"
            ),
            "notice": "Shopify checks selected variant options only; WooCommerce checks source product fields. Required preferences exclude unverified candidates."
        },
        "results": results,
        "errors": errors,
        "coverage": {
            "shopify": "GLOBAL_CATALOG",
            "woocommerce": "EXPLICIT_STORE_URLS" if len(urls) > 1 else "ONLY_THE_EXPLICIT_STORE_URL" if urls else "NOT_SEARCHED_NO_STORE_URL",
            "woocommerce_stores_requested": len(urls),
        },
        "epistemic_status": "OBSERVED" if results else "NOT_OBSERVED",
        "purchase_authorized": False,
        "orders_created": False,
        "payments_authorized": False,
    }
