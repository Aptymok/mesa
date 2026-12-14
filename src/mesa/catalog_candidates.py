"""Bounded buyer-facing observations from provider-returned variants."""
from __future__ import annotations

import json
import re
from decimal import Decimal, InvalidOperation
from typing import Any
from urllib.parse import urlsplit


def _text(value: Any, limit: int = 300) -> str:
    return value.strip()[:limit] if isinstance(value, str) else ""


def _url(value: Any) -> str:
    value = _text(value, 1800)
    try:
        parsed = urlsplit(value)
        return value if parsed.scheme == "https" and parsed.hostname and not parsed.username and not parsed.password else ""
    except ValueError:
        return ""


def _normalized(value: str) -> str:
    value = value.casefold().strip()
    match = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(?:m|meters?|metres?|metros?)", value)
    if match:
        return str(Decimal(match.group(1)).normalize()) + " m"
    return re.sub(r"\s+", " ", value)


def _products(entry: dict) -> list:
    if isinstance(entry.get("products"), list):
        return entry["products"]
    result = entry.get("result") or {}
    for part in result.get("content", []):
        if isinstance(part, dict) and part.get("type") == "text":
            try:
                data = json.loads(part["text"])
                if isinstance(data, dict) and isinstance(data.get("products"), list):
                    return data["products"]
            except (ValueError, KeyError, TypeError):
                pass
    return []


def shopify_candidates(entry: dict, preferences: str | None) -> list[dict]:
    """Match exact selected variant labels, never parent options or image captions."""
    terms = [x.strip() for x in re.split(r"[,;]", preferences or "") if x.strip()]
    candidates = []
    for product in _products(entry)[:20]:
        if not isinstance(product, dict):
            continue
        for variant in (product.get("variants") or [])[:10]:
            if not isinstance(variant, dict) or not variant.get("id"):
                continue
            options = [{"name": _text(o.get("name")), "label": _text(o.get("label"))}
                       for o in variant.get("options", []) if isinstance(o, dict)]
            labels = {_normalized(o["label"]) for o in options if o["label"]}
            matched = [term for term in terms if _normalized(term) in labels]
            seller = variant.get("seller") or {}
            price = variant.get("price") or {}
            image = next((_url(m.get("url")) for m in variant.get("media", [])
                          if isinstance(m, dict) and m.get("type") == "image" and _url(m.get("url"))), "")
            availability = (variant.get("availability") or {}).get("available")
            shipping = []
            for method in (variant.get("fulfillment") or {}).get("methods", []):
                if isinstance(method, dict) and method.get("type") == "shipping":
                    for option in method.get("options", [])[:2]:
                        if isinstance(option, dict):
                            total = option.get("total") or {}
                            shipping.append({"title": _text(option.get("title")),
                                             "amount_minor": total.get("amount"), "currency": _text(total.get("currency"), 3)})
            candidates.append({
                "provider": "shopify_global_catalog", "variant_id": _text(variant["id"]),
                "title": _text(variant.get("title") or product.get("title")), "merchant": _text(seller.get("name")),
                "merchant_url": _url(seller.get("url")), "product_url": _url(variant.get("url")),
                "image_url": image, "price_minor": price.get("amount"), "currency": _text(price.get("currency"), 3),
                "available": availability if isinstance(availability, bool) else None,
                "options": options[:12], "shipping": shipping[:4],
                "matched_preferences": matched, "unverified_preferences": [t for t in terms if t not in matched],
                "preference_evaluation": "NOT_APPLICABLE" if not terms else "MATCHED" if len(matched) == len(terms) else "PARTIAL" if matched else "NOT_VERIFIED",
                "codi_status": "NOT_VERIFIED",
            })
    return sorted(candidates, key=lambda c: (-len(c["matched_preferences"]), c["available"] is not True))[:50]
