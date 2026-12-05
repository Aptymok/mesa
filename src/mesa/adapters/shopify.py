"""Read-only Shopify Admin GraphQL adapter for merchant catalog observations."""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Mapping
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


SHOPIFY_API_VERSION = "2026-10"
_VARIANTS_QUERY = """
query MesaProductVariants($first: Int!, $after: String) {
  productVariants(first: $first, after: $after) {
    edges {
      cursor
      node {
        id
        title
        sku
        price { amount currencyCode }
        inventoryQuantity
        availableForSale
        updatedAt
        product { id title status }
        inventoryItem {
          tracked
          inventoryLevels(first: 20) {
            edges {
              node {
                isActive
                updatedAt
                location { id name }
                quantities(names: ["available"]) { name quantity }
              }
            }
          }
          pageInfo { hasNextPage }
        }
      }
    }
    pageInfo { hasNextPage endCursor }
  }
}
"""


class ShopifyApiError(RuntimeError):
    """Shopify API request or response could not be trusted."""


@dataclass(frozen=True, slots=True)
class ShopifyLocationQuantity:
    location_id: str
    location_name: str
    available_quantity: int | None
    is_active: bool
    observed_at: str


@dataclass(frozen=True, slots=True)
class ShopifyVariantObservation:
    variant_id: str
    product_id: str
    product_title: str
    product_status: str
    variant_title: str
    sku: str | None
    price_amount: str
    currency: str
    aggregate_sellable_quantity: int | None
    inventory_tracked: bool
    available_for_sale: bool
    updated_at: str
    location_quantities: tuple[ShopifyLocationQuantity, ...]
    source_reference: str
    observed_at: str
    epistemic_status: str = "OBSERVED"


@dataclass(frozen=True, slots=True)
class ShopifyCatalogSnapshot:
    shop_domain: str
    api_version: str
    observed_at: str
    variants: tuple[ShopifyVariantObservation, ...]
    pages_read: int


def _required_string(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ShopifyApiError(f"Shopify response omitted {label}.")
    return value


def _parse_variant(node: Mapping[str, Any], observed_at: str) -> ShopifyVariantObservation:
    product = node.get("product")
    price = node.get("price")
    inventory_item = node.get("inventoryItem")
    if not isinstance(product, dict) or not isinstance(price, dict) or not isinstance(inventory_item, dict):
        raise ShopifyApiError("Shopify variant response omitted product, price, or inventory item.")

    amount = _required_string(price.get("amount"), "variant price amount")
    currency = _required_string(price.get("currencyCode"), "variant currency")
    tracked = inventory_item.get("tracked")
    available_for_sale = node.get("availableForSale")
    if not isinstance(tracked, bool) or not isinstance(available_for_sale, bool):
        raise ShopifyApiError("Shopify variant inventory or availability state is not boolean.")

    aggregate_quantity = node.get("inventoryQuantity")
    if aggregate_quantity is not None and (not isinstance(aggregate_quantity, int) or isinstance(aggregate_quantity, bool)):
        raise ShopifyApiError("Shopify aggregate inventory quantity is not an integer or null.")

    levels_connection = inventory_item.get("inventoryLevels")
    if not isinstance(levels_connection, dict):
        raise ShopifyApiError("Shopify inventoryLevels connection is missing.")
    edges = levels_connection.get("edges")
    level_page_info = levels_connection.get("pageInfo")
    if not isinstance(level_page_info, dict) or level_page_info.get("hasNextPage") is not False:
        raise ShopifyApiError("Shopify inventory locations exceed the single-page snapshot limit.")
    if not isinstance(edges, list):
        raise ShopifyApiError("Shopify inventoryLevels edges are missing.")

    locations: list[ShopifyLocationQuantity] = []
    for edge in edges:
        level = edge.get("node") if isinstance(edge, dict) else None
        if not isinstance(level, dict):
            raise ShopifyApiError("Shopify inventory level record is malformed.")
        location = level.get("location")
        if not isinstance(location, dict):
            raise ShopifyApiError("Shopify inventory location is missing.")
        quantities = level.get("quantities")
        if not isinstance(quantities, list):
            raise ShopifyApiError("Shopify inventory quantity list is missing.")
        available = next(
            (item.get("quantity") for item in quantities
             if isinstance(item, dict) and item.get("name") == "available"),
            None,
        )
        if available is not None and (not isinstance(available, int) or isinstance(available, bool)):
            raise ShopifyApiError("Shopify location availability is not an integer or null.")
        is_active = level.get("isActive")
        if not isinstance(is_active, bool):
            raise ShopifyApiError("Shopify inventory-level activation state is not boolean.")
        locations.append(ShopifyLocationQuantity(
            location_id=_required_string(location.get("id"), "inventory location ID"),
            location_name=_required_string(location.get("name"), "inventory location name"),
            available_quantity=available,
            is_active=is_active,
            observed_at=_required_string(level.get("updatedAt"), "inventory-level updatedAt"),
        ))

    return ShopifyVariantObservation(
        variant_id=_required_string(node.get("id"), "variant ID"),
        product_id=_required_string(product.get("id"), "product ID"),
        product_title=_required_string(product.get("title"), "product title"),
        product_status=_required_string(product.get("status"), "product status"),
        variant_title=_required_string(node.get("title"), "variant title"),
        sku=node.get("sku") if isinstance(node.get("sku"), str) else None,
        price_amount=amount,
        currency=currency,
        aggregate_sellable_quantity=aggregate_quantity,
        inventory_tracked=tracked,
        available_for_sale=available_for_sale,
        updated_at=_required_string(node.get("updatedAt"), "variant updatedAt"),
        location_quantities=tuple(locations),
        source_reference=_required_string(node.get("id"), "variant source ID"),
        observed_at=observed_at,
    )


class ShopifyAdminClient:
    """Read-only Admin GraphQL client. It does not reserve or mutate inventory."""

    def __init__(
        self,
        shop_domain: str | None = None,
        access_token: str | None = None,
        *,
        api_version: str = SHOPIFY_API_VERSION,
        timeout_seconds: float = 15.0,
    ) -> None:
        shop = shop_domain or os.environ.get("SHOPIFY_SHOP_DOMAIN", "")
        token = access_token or os.environ.get("SHOPIFY_ADMIN_ACCESS_TOKEN", "")
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9-]*\.myshopify\.com", shop):
            raise ValueError("SHOPIFY_SHOP_DOMAIN must be a verified *.myshopify.com domain.")
        if not token:
            raise ValueError("SHOPIFY_ADMIN_ACCESS_TOKEN is required.")
        if not re.fullmatch(r"\d{4}-\d{2}", api_version):
            raise ValueError("Shopify API version must use YYYY-MM.")
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive.")
        self.shop_domain = shop.lower()
        self._token = token
        self.api_version = api_version
        self._timeout = timeout_seconds
        self._endpoint = (
            f"https://{self.shop_domain}/admin/api/{self.api_version}/graphql.json"
        )

    def _graphql(self, variables: Mapping[str, Any]) -> dict[str, Any]:
        body = json.dumps(
            {"query": _VARIANTS_QUERY, "variables": dict(variables)},
            separators=(",", ":"),
            ensure_ascii=False,
        ).encode("utf-8")
        request = Request(
            self._endpoint,
            data=body,
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
                "X-Shopify-Access-Token": self._token,
            },
            method="POST",
        )
        try:
            with urlopen(request, timeout=self._timeout) as response:
                decoded = json.loads(response.read().decode("utf-8"))
        except HTTPError as exc:
            raise ShopifyApiError(f"Shopify Admin API returned HTTP {exc.code}.") from exc
        except (URLError, TimeoutError, OSError) as exc:
            raise ShopifyApiError("Shopify Admin API request failed before a response was confirmed.") from exc
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ShopifyApiError("Shopify Admin API returned invalid JSON.") from exc

        if not isinstance(decoded, dict):
            raise ShopifyApiError("Shopify GraphQL response is not an object.")
        errors = decoded.get("errors")
        if errors:
            # Avoid echoing request headers or credential-bearing context.
            raise ShopifyApiError("Shopify GraphQL returned one or more errors.")
        data = decoded.get("data")
        if not isinstance(data, dict):
            raise ShopifyApiError("Shopify GraphQL response omitted data.")
        return data

    def list_variant_observations(
        self,
        *,
        page_size: int = 10,
        max_pages: int = 100,
    ) -> ShopifyCatalogSnapshot:
        """Read all product variants, preserving unknown stock as null rather than zero."""
        if not (1 <= page_size <= 10):
            raise ValueError("page_size must be between 1 and 10 to keep nested inventory query cost bounded.")
        if max_pages <= 0:
            raise ValueError("max_pages must be positive.")

        observed_at = datetime.now(timezone.utc).isoformat()
        variants: list[ShopifyVariantObservation] = []
        cursor: str | None = None
        pages = 0
        seen_cursors: set[str] = set()

        while True:
            data = self._graphql({"first": page_size, "after": cursor})
            connection = data.get("productVariants")
            if not isinstance(connection, dict):
                raise ShopifyApiError("Shopify response omitted productVariants.")
            edges = connection.get("edges")
            page_info = connection.get("pageInfo")
            if not isinstance(edges, list) or not isinstance(page_info, dict):
                raise ShopifyApiError("Shopify productVariants pagination is malformed.")

            for edge in edges:
                node = edge.get("node") if isinstance(edge, dict) else None
                if not isinstance(node, dict):
                    raise ShopifyApiError("Shopify product variant edge is malformed.")
                variants.append(_parse_variant(node, observed_at))

            pages += 1
            has_next = page_info.get("hasNextPage")
            next_cursor = page_info.get("endCursor")
            if not isinstance(has_next, bool):
                raise ShopifyApiError("Shopify pageInfo.hasNextPage is not boolean.")
            if not has_next:
                break
            if not isinstance(next_cursor, str) or not next_cursor or next_cursor in seen_cursors:
                raise ShopifyApiError("Shopify pagination cursor is missing or repeated.")
            if pages >= max_pages:
                raise ShopifyApiError("Shopify catalog exceeded the configured page limit.")
            seen_cursors.add(next_cursor)
            cursor = next_cursor

        return ShopifyCatalogSnapshot(
            shop_domain=self.shop_domain,
            api_version=self.api_version,
            observed_at=observed_at,
            variants=tuple(variants),
            pages_read=pages,
        )
