"""Provider-neutral, evidence-preserving catalog observation contract."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class CatalogLocationObservation:
    location_id: str
    location_name: str
    available_quantity: int | None
    is_active: bool
    observed_at: str


@dataclass(frozen=True, slots=True)
class CatalogItemObservation:
    merchant_id: str
    provider: str
    external_product_id: str
    external_variant_id: str | None
    title: str
    variant_label: str | None
    sku: str | None
    price_amount: str | None
    currency: str
    product_status: str
    variant_status: str | None
    availability_signal: str
    purchasable: bool
    stock_quantity: int | None
    stock_tracking: bool | str
    locations: tuple[CatalogLocationObservation, ...]
    source_reference: str
    updated_at: str | None
    observed_at: str
    epistemic_status: str = "OBSERVED"


@dataclass(frozen=True, slots=True)
class CatalogSnapshot:
    merchant_id: str
    provider: str
    store_reference: str
    observed_at: str
    items: tuple[CatalogItemObservation, ...]


def normalize_shopify_snapshot(snapshot: Any, *, merchant_id: str) -> CatalogSnapshot:
    if not merchant_id.strip():
        raise ValueError("merchant_id is required.")
    items = []
    for variant in snapshot.variants:
        locations = tuple(
            CatalogLocationObservation(
                location_id=location.location_id,
                location_name=location.location_name,
                available_quantity=location.available_quantity,
                is_active=location.is_active,
                observed_at=location.observed_at,
            )
            for location in variant.location_quantities
        )
        items.append(CatalogItemObservation(
            merchant_id=merchant_id,
            provider="shopify",
            external_product_id=variant.product_id,
            external_variant_id=variant.variant_id,
            title=variant.product_title,
            variant_label=variant.variant_title,
            sku=variant.sku,
            price_amount=variant.price_amount,
            currency=variant.currency,
            product_status=variant.product_status,
            variant_status=None,
            availability_signal="AVAILABLE_FOR_SALE" if variant.available_for_sale else "NOT_AVAILABLE_FOR_SALE",
            purchasable=variant.available_for_sale,
            stock_quantity=variant.aggregate_sellable_quantity,
            stock_tracking=variant.inventory_tracked,
            locations=locations,
            source_reference=variant.source_reference,
            updated_at=variant.updated_at,
            observed_at=variant.observed_at,
            epistemic_status=variant.epistemic_status,
        ))
    return CatalogSnapshot(
        merchant_id=merchant_id,
        provider="shopify",
        store_reference=snapshot.shop_domain,
        observed_at=snapshot.observed_at,
        items=tuple(items),
    )


def normalize_woocommerce_snapshot(snapshot: Any, *, merchant_id: str) -> CatalogSnapshot:
    if not merchant_id.strip():
        raise ValueError("merchant_id is required.")
    items = []
    for variant in snapshot.variants:
        items.append(CatalogItemObservation(
            merchant_id=merchant_id,
            provider="woocommerce",
            external_product_id=str(variant.product_id),
            external_variant_id=str(variant.variation_id) if variant.variation_id is not None else None,
            title=variant.product_name,
            variant_label=variant.variant_label,
            sku=variant.sku,
            price_amount=variant.price_amount,
            currency=variant.currency,
            product_status=variant.product_status,
            variant_status=variant.variant_status,
            availability_signal=variant.stock_status,
            purchasable=variant.purchasable,
            stock_quantity=variant.stock_quantity,
            stock_tracking=variant.manage_stock,
            locations=(),
            source_reference=variant.source_reference,
            updated_at=variant.updated_at,
            observed_at=variant.observed_at,
            epistemic_status=variant.epistemic_status,
        ))
    return CatalogSnapshot(
        merchant_id=merchant_id,
        provider="woocommerce",
        store_reference=snapshot.store_url,
        observed_at=snapshot.observed_at,
        items=tuple(items),
    )
