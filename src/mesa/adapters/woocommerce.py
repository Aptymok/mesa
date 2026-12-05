"""Read-only WooCommerce REST API v3 adapter for merchant catalog observations."""
from __future__ import annotations

import base64
import json
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Mapping
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit, urlunsplit
from urllib.request import Request, urlopen


class WooCommerceApiError(RuntimeError):
    """WooCommerce API request or response could not be trusted."""


@dataclass(frozen=True, slots=True)
class WooCommerceVariantObservation:
    product_id: int
    variation_id: int | None
    product_name: str
    variant_label: str | None
    sku: str | None
    price_amount: str | None
    currency: str
    product_status: str
    variant_status: str | None
    stock_status: str
    stock_quantity: int | None
    manage_stock: bool | str
    purchasable: bool
    permalink: str | None
    updated_at: str | None
    source_reference: str
    observed_at: str
    epistemic_status: str = "OBSERVED"


@dataclass(frozen=True, slots=True)
class WooCommerceCatalogSnapshot:
    store_url: str
    observed_at: str
    currency: str
    products_pages_read: int
    variation_pages_read: int
    variants: tuple[WooCommerceVariantObservation, ...]


def _positive_id(value: Any, label: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        raise WooCommerceApiError(f"WooCommerce response omitted a valid {label}.")
    return value


def _stock_quantity(value: Any) -> int | None:
    if value is None:
        return None
    if not isinstance(value, int) or isinstance(value, bool):
        raise WooCommerceApiError("WooCommerce stock_quantity is not an integer or null.")
    return value


def _manage_stock(value: Any) -> bool | str:
    if isinstance(value, bool):
        return value
    if value == "parent":
        return "parent"
    raise WooCommerceApiError("WooCommerce manage_stock has an unsupported value.")


def _variant_label(attributes: Any) -> str | None:
    if not isinstance(attributes, list):
        return None
    parts = []
    for item in attributes:
        if not isinstance(item, dict):
            continue
        name = item.get("name")
        option = item.get("option")
        if isinstance(name, str) and isinstance(option, str) and option:
            parts.append(f"{name}: {option}")
    return ", ".join(parts) if parts else None


def _parse_product(product: Mapping[str, Any], currency: str, observed_at: str) -> WooCommerceVariantObservation:
    product_id = _positive_id(product.get("id"), "product ID")
    name = product.get("name")
    status = product.get("status")
    stock_status = product.get("stock_status")
    purchasable = product.get("purchasable")
    if not all(isinstance(value, str) and value for value in (name, status, stock_status)):
        raise WooCommerceApiError("WooCommerce product is missing name, status, or stock_status.")
    if not isinstance(purchasable, bool):
        raise WooCommerceApiError("WooCommerce product purchasable state is not boolean.")
    price = product.get("price")
    if price is not None and not isinstance(price, str):
        raise WooCommerceApiError("WooCommerce product price is not a string or null.")
    permalink = product.get("permalink")
    updated = product.get("date_modified_gmt") or product.get("date_modified")
    return WooCommerceVariantObservation(
        product_id=product_id,
        variation_id=None,
        product_name=name,
        variant_label=None,
        sku=product.get("sku") if isinstance(product.get("sku"), str) else None,
        price_amount=price or None,
        currency=currency,
        product_status=status,
        variant_status=None,
        stock_status=stock_status,
        stock_quantity=_stock_quantity(product.get("stock_quantity")),
        manage_stock=_manage_stock(product.get("manage_stock")),
        purchasable=purchasable,
        permalink=permalink if isinstance(permalink, str) else None,
        updated_at=updated if isinstance(updated, str) else None,
        source_reference=f"woocommerce:product:{product_id}",
        observed_at=observed_at,
    )


def _parse_variation(
    variation: Mapping[str, Any],
    *,
    product_id: int,
    product_name: str,
    product_permalink: str | None,
    product_status: str,
    currency: str,
    observed_at: str,
) -> WooCommerceVariantObservation:
    variation_id = _positive_id(variation.get("id"), "variation ID")
    status = variation.get("status")
    stock_status = variation.get("stock_status")
    purchasable = variation.get("purchasable")
    if not all(isinstance(value, str) and value for value in (status, stock_status)):
        raise WooCommerceApiError("WooCommerce variation is missing status or stock_status.")
    if not isinstance(purchasable, bool):
        raise WooCommerceApiError("WooCommerce variation purchasable state is not boolean.")
    price = variation.get("price")
    if price is not None and not isinstance(price, str):
        raise WooCommerceApiError("WooCommerce variation price is not a string or null.")
    updated = variation.get("date_modified_gmt") or variation.get("date_modified")
    permalink = variation.get("permalink") or product_permalink
    return WooCommerceVariantObservation(
        product_id=product_id,
        variation_id=variation_id,
        product_name=product_name,
        variant_label=_variant_label(variation.get("attributes")),
        sku=variation.get("sku") if isinstance(variation.get("sku"), str) else None,
        price_amount=price or None,
        currency=currency,
        product_status=product_status,
        variant_status=status,
        stock_status=stock_status,
        stock_quantity=_stock_quantity(variation.get("stock_quantity")),
        manage_stock=_manage_stock(variation.get("manage_stock")),
        purchasable=purchasable,
        permalink=permalink if isinstance(permalink, str) else None,
        updated_at=updated if isinstance(updated, str) else None,
        source_reference=f"woocommerce:product:{product_id}:variation:{variation_id}",
        observed_at=observed_at,
    )


class WooCommerceClient:
    """Read-only WooCommerce REST API v3 client; it does not mutate store data."""

    def __init__(
        self,
        store_url: str | None = None,
        consumer_key: str | None = None,
        consumer_secret: str | None = None,
        *,
        timeout_seconds: float = 15.0,
    ) -> None:
        raw_url = store_url or os.environ.get("WOOCOMMERCE_STORE_URL", "")
        key = consumer_key or os.environ.get("WOOCOMMERCE_CONSUMER_KEY", "")
        secret = consumer_secret or os.environ.get("WOOCOMMERCE_CONSUMER_SECRET", "")
        parsed = urlsplit(raw_url)
        if parsed.scheme != "https" or not parsed.netloc or parsed.username or parsed.password:
            raise ValueError("WooCommerce store URL must be HTTPS and must not contain credentials.")
        if parsed.query or parsed.fragment:
            raise ValueError("WooCommerce store URL must not contain a query string or fragment.")
        if not key or not secret:
            raise ValueError("WooCommerce consumer key and secret are required.")
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive.")
        self.store_url = urlunsplit((parsed.scheme, parsed.netloc, parsed.path.rstrip("/"), "", ""))
        self._authorization = "Basic " + base64.b64encode(
            f"{key}:{secret}".encode("utf-8")
        ).decode("ascii")
        self._timeout = timeout_seconds
        self._base_api = f"{self.store_url}/wp-json/wc/v3"

    def _get(self, path: str, params: Mapping[str, Any] | None = None) -> tuple[Any, Mapping[str, str]]:
        query = urlencode(dict(params or {}), doseq=True)
        url = f"{self._base_api}/{path.lstrip('/')}"
        if query:
            url = f"{url}?{query}"
        request = Request(
            url,
            headers={
                "Authorization": self._authorization,
                "Accept": "application/json",
            },
            method="GET",
        )
        try:
            with urlopen(request, timeout=self._timeout) as response:
                payload = json.loads(response.read().decode("utf-8"))
                headers = {key.lower(): value for key, value in response.headers.items()}
        except HTTPError as exc:
            raise WooCommerceApiError(f"WooCommerce API returned HTTP {exc.code}.") from exc
        except (URLError, TimeoutError, OSError) as exc:
            raise WooCommerceApiError("WooCommerce API request failed before a response was confirmed.") from exc
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise WooCommerceApiError("WooCommerce API returned invalid JSON.") from exc
        return payload, headers

    def _list_pages(self, path: str, *, per_page: int, max_pages: int, extra: Mapping[str, Any] | None = None) -> tuple[list[dict[str, Any]], int]:
        results: list[dict[str, Any]] = []
        page = 1
        total_pages: int | None = None
        while total_pages is None or page <= total_pages:
            params = {"per_page": per_page, "page": page, **dict(extra or {})}
            payload, headers = self._get(path, params)
            if not isinstance(payload, list):
                raise WooCommerceApiError("WooCommerce collection response is not an array.")
            for item in payload:
                if not isinstance(item, dict):
                    raise WooCommerceApiError("WooCommerce collection contains a malformed record.")
                results.append(item)
            raw_total = headers.get("x-wp-totalpages")
            if raw_total is None or not raw_total.isdigit():
                raise WooCommerceApiError("WooCommerce pagination omitted X-WP-TotalPages.")
            reported_total = int(raw_total)
            if total_pages is None:
                total_pages = reported_total
                if total_pages > max_pages:
                    raise WooCommerceApiError("WooCommerce collection exceeded the configured page limit.")
            elif reported_total != total_pages:
                raise WooCommerceApiError("WooCommerce pagination changed during catalog read.")
            page += 1
        return results, total_pages or 0

    def get_currency(self) -> str:
        payload, _ = self._get("settings/general/woocommerce_currency")
        if not isinstance(payload, dict) or payload.get("id") != "woocommerce_currency":
            raise WooCommerceApiError("WooCommerce currency setting response is malformed.")
        currency = payload.get("value")
        if not isinstance(currency, str) or len(currency) != 3 or not currency.isalpha():
            raise WooCommerceApiError("WooCommerce store currency is missing or invalid.")
        return currency.upper()

    def list_catalog_observations(
        self,
        *,
        per_page: int = 100,
        max_pages: int = 100,
    ) -> WooCommerceCatalogSnapshot:
        if not (1 <= per_page <= 100):
            raise ValueError("per_page must be between 1 and 100.")
        if max_pages <= 0:
            raise ValueError("max_pages must be positive.")

        observed_at = datetime.now(timezone.utc).isoformat()
        currency = self.get_currency()
        products: list[dict[str, Any]] = []
        page = 1
        total_pages: int | None = None
        while True:
            payload, headers = self._get(
                "products",
                {"per_page": per_page, "page": page, "status": "publish"},
            )
            if not isinstance(payload, list):
                raise WooCommerceApiError("WooCommerce products response is not an array.")
            if any(not isinstance(item, dict) for item in payload):
                raise WooCommerceApiError("WooCommerce product page contains a malformed record.")
            products.extend(payload)
            raw_total = headers.get("x-wp-totalpages")
            if raw_total is None or not raw_total.isdigit():
                raise WooCommerceApiError("WooCommerce products omitted X-WP-TotalPages.")
            reported_total = int(raw_total)
            if total_pages is None:
                total_pages = reported_total
            elif reported_total != total_pages:
                raise WooCommerceApiError("WooCommerce product pagination changed during read.")
            if page >= total_pages:
                break
            if page >= max_pages:
                raise WooCommerceApiError("WooCommerce catalog exceeded the configured page limit.")
            page += 1

        observations: list[WooCommerceVariantObservation] = []
        variation_pages_read = 0
        for product in products:
            product_type = product.get("type")
            if product_type == "variable":
                product_id = _positive_id(product.get("id"), "product ID")
                product_name = product.get("name")
                if not isinstance(product_name, str) or not product_name:
                    raise WooCommerceApiError("Variable product omitted its name.")
                product_permalink = product.get("permalink") if isinstance(product.get("permalink"), str) else None
                variations, pages = self._list_pages(
                    f"products/{product_id}/variations",
                    per_page=per_page,
                    extra={"status": "publish"},
                    max_pages=max_pages,
                )
                variation_pages_read += pages
                for variation in variations:
                    observations.append(_parse_variation(
                        variation,
                        product_id=product_id,
                        product_name=product_name,
                        product_permalink=product_permalink,
                        product_status=str(product.get("status", "")),
                        currency=currency,
                        observed_at=observed_at,
                    ))
            elif product_type in ("simple", "external", "grouped"):
                observations.append(_parse_product(product, currency, observed_at))

        return WooCommerceCatalogSnapshot(
            store_url=self.store_url,
            observed_at=observed_at,
            currency=currency,
            products_pages_read=total_pages or 0,
            variation_pages_read=variation_pages_read,
            variants=tuple(observations),
        )
