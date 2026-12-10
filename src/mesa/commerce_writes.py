"""Guarded commerce order creation and independent fulfillment reconciliation adapters."""
from __future__ import annotations

import base64
import hashlib
import json
import socket
import ssl
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Callable, Mapping

from mesa.connector_hub import validate_public_https_url


class CommerceWriteError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class OrderCommand:
    operation_id: str
    merchant_id: str
    buyer_id: str
    authorization_id: str
    offer_id: str
    source_reference: str
    quantity: int
    amount: str
    currency: str
    description: str
    idempotency_key: str


@dataclass(frozen=True, slots=True)
class OrderObservation:
    external_order_id: str
    provider_status: str
    fulfillment_status: str
    source_reference: str
    observed_at: str
    total_amount: str | None = None
    currency: str | None = None


class CommerceOrderAdapter:
    def create_order(self, command: OrderCommand) -> OrderObservation:
        raise NotImplementedError
    def get_fulfillment_status(self, external_order_id: str) -> OrderObservation:
        raise NotImplementedError
    def find_order_by_idempotency_key(self, idempotency_key: str) -> OrderObservation | None:
        """Find a prior provider-side order before any retry; None means not observed."""
        return None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class _JsonHttp:
    def __init__(self, *, timeout_seconds: float = 15, opener: Any = None):
        if timeout_seconds <= 0 or timeout_seconds > 45:
            raise ValueError("Commerce API timeout must be between 0 and 45 seconds.")
        self.timeout = timeout_seconds
        self.opener = opener or urllib.request.build_opener(_NoRedirect())

    def request(self, url: str, *, method: str, headers: Mapping[str, str],
                body: Mapping[str, Any] | None = None) -> Any:
        normalized, _ = validate_public_https_url(url)
        data = None if body is None else json.dumps(body, separators=(",", ":")).encode()
        request = urllib.request.Request(normalized, data=data, headers=dict(headers), method=method)
        try:
            response = self.opener.open(request, timeout=self.timeout)
            raw = response.read(1_000_001)
        except urllib.error.HTTPError as exc:
            raise CommerceWriteError(f"Commerce provider returned HTTP {exc.code}.") from exc
        except (urllib.error.URLError, TimeoutError, socket.timeout, OSError, ssl.SSLError) as exc:
            raise CommerceWriteError("Commerce provider outcome is unknown; reconcile before retrying.") from exc
        if len(raw) > 1_000_000:
            raise CommerceWriteError("Commerce provider response exceeds 1 MB.")
        try:
            return json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise CommerceWriteError("Commerce provider returned invalid JSON.") from exc


class ShopifyOrderAdapter(CommerceOrderAdapter):
    def __init__(self, *, shop_domain: str, access_token: str, api_version: str = "2026-10",
                 http: _JsonHttp | None = None):
        if not shop_domain.endswith(".myshopify.com") or not access_token:
            raise ValueError("Verified Shopify shop domain and access token are required.")
        self.shop = shop_domain
        self.token = access_token
        self.version = api_version
        self.http = http or _JsonHttp()
        self.endpoint = f"https://{shop_domain}/admin/api/{api_version}/graphql.json"

    def _graphql(self, query: str, variables: Mapping[str, Any]) -> Mapping[str, Any]:
        result = self.http.request(self.endpoint, method="POST",
            headers={"Content-Type": "application/json", "Accept": "application/json",
                     "X-Shopify-Access-Token": self.token},
            body={"query": query, "variables": dict(variables)})
        if not isinstance(result, dict) or result.get("errors"):
            raise CommerceWriteError("Shopify GraphQL request was not accepted.")
        return result.get("data", {})

    def get_item_price(self, source_reference: str) -> tuple[str, str]:
        query = """query MesaVariantPrice($id: ID!) {
          node(id: $id) { ... on ProductVariant { id price { amount currencyCode } } }
        }"""
        data = self._graphql(query, {"id": source_reference})
        node = data.get("node") if isinstance(data, dict) else None
        price = node.get("price") if isinstance(node, dict) else None
        if not isinstance(price, dict) or not price.get("amount") or not price.get("currencyCode"):
            raise CommerceWriteError("Shopify current variant price could not be independently observed.")
        return str(price["amount"]), str(price["currencyCode"])

    def create_order(self, command: OrderCommand) -> OrderObservation:
        query = """mutation MesaOrderCreate($order: OrderCreateOrderInput!) {
          orderCreate(order: $order) {
            order { id name displayFinancialStatus displayFulfillmentStatus }
            userErrors { field message }
          }
        }"""
        data = self._graphql(query, {"order": {
            "currency": command.currency,
            "lineItems": [{"variantId": command.source_reference, "quantity": command.quantity}],
            "note": "MESA operation " + command.operation_id,
            "tags": ["MESA", "mesa-idempotency-" + command.idempotency_key[:24]],
        }})
        payload = data.get("orderCreate", {}) if isinstance(data, dict) else {}
        if payload.get("userErrors"):
            raise CommerceWriteError("Shopify rejected the authorized order request.")
        order = payload.get("order")
        if not isinstance(order, dict) or not order.get("id"):
            raise CommerceWriteError("Shopify did not return an order identity; outcome requires reconciliation.")
        return OrderObservation(str(order["id"]), str(order.get("displayFinancialStatus", "NOT_REPORTED")),
            str(order.get("displayFulfillmentStatus", "NOT_REPORTED")), "shopify:orderCreate",
            datetime.now(timezone.utc).isoformat())

    def get_fulfillment_status(self, external_order_id: str) -> OrderObservation:
        query = """query MesaOrderStatus($id: ID!) {
          order(id: $id) {
            id displayFinancialStatus displayFulfillmentStatus
            totalPriceSet { shopMoney { amount currencyCode } }
          }
        }"""
        data = self._graphql(query, {"id": external_order_id})
        order = data.get("order") if isinstance(data, dict) else None
        if not isinstance(order, dict) or not order.get("id"):
            raise CommerceWriteError("Shopify order status was not independently observable.")
        money = (order.get("totalPriceSet") or {}).get("shopMoney") or {}
        return OrderObservation(str(order["id"]), str(order.get("displayFinancialStatus", "NOT_REPORTED")),
            str(order.get("displayFulfillmentStatus", "NOT_REPORTED")), "shopify:order-query",
            datetime.now(timezone.utc).isoformat(),
            str(money.get("amount")) if money.get("amount") is not None else None,
            str(money.get("currencyCode")) if money.get("currencyCode") else None)

    def find_order_by_idempotency_key(self, idempotency_key: str) -> OrderObservation | None:
        if not idempotency_key.strip():
            raise CommerceWriteError("Shopify idempotency key is required for reconciliation.")
        tag = "mesa-idempotency-" + idempotency_key[:24]
        query = """query MesaFindOrderByIdempotency($query: String!) {
          orders(first: 3, query: $query) {
            nodes { id tags displayFinancialStatus displayFulfillmentStatus }
          }
        }"""
        data = self._graphql(query, {"query": "tag:" + tag})
        connection = data.get("orders", {}) if isinstance(data, dict) else {}
        nodes = connection.get("nodes", []) if isinstance(connection, dict) else []
        matches = [item for item in nodes if isinstance(item, dict) and tag in item.get("tags", [])]
        if len(matches) > 1:
            raise CommerceWriteError("Multiple Shopify orders share the MESA idempotency tag; manual reconciliation is required.")
        if not matches:
            return None
        order = matches[0]
        if not order.get("id"):
            raise CommerceWriteError("Shopify idempotency search returned an order without an identity.")
        return OrderObservation(str(order["id"]), str(order.get("displayFinancialStatus", "NOT_REPORTED")),
            str(order.get("displayFulfillmentStatus", "NOT_REPORTED")), "shopify:idempotency-search",
            datetime.now(timezone.utc).isoformat())


class WooCommerceOrderAdapter(CommerceOrderAdapter):
    def __init__(self, *, store_url: str, consumer_key: str, consumer_secret: str,
                 http: _JsonHttp | None = None):
        normalized, _ = validate_public_https_url(store_url)
        self.base = normalized.rstrip("/")
        self.auth = "Basic " + base64.b64encode(f"{consumer_key}:{consumer_secret}".encode()).decode()
        self.http = http or _JsonHttp()

    def _request(self, path: str, method: str, body: Mapping[str, Any] | None = None) -> Any:
        url = self.base + "/wp-json/wc/v3/" + path
        return self.http.request(url, method=method,
            headers={"Authorization": self.auth, "Content-Type": "application/json",
                     "Accept": "application/json"}, body=body)

    def get_item_price(self, source_reference: str) -> tuple[str, str]:
        raw_product_id = str(source_reference).rsplit(":", 1)[-1]
        if not raw_product_id.isdigit():
            raise CommerceWriteError("WooCommerce product reference is not numeric.")
        result = self._request("products/" + raw_product_id, "GET")
        if not isinstance(result, dict) or result.get("price") is None or not result.get("currency"):
            raise CommerceWriteError("WooCommerce current product price could not be independently observed.")
        return str(result["price"]), str(result["currency"])

    def create_order(self, command: OrderCommand) -> OrderObservation:
        raw_product_id = str(command.source_reference).rsplit(":", 1)[-1]
        try:
            product_id = int(raw_product_id)
        except (TypeError, ValueError) as exc:
            raise CommerceWriteError("WooCommerce order requires an observed numeric product ID.") from exc
        result = self._request("orders", "POST", {
            "status": "pending", "currency": command.currency,
            "customer_note": "MESA operation " + command.operation_id + " idempotency " + command.idempotency_key,
            "line_items": [{"product_id": product_id, "quantity": command.quantity}],
            "meta_data": [{"key": "_mesa_idempotency_key", "value": command.idempotency_key}],
        })
        if not isinstance(result, dict) or not result.get("id"):
            raise CommerceWriteError("WooCommerce did not return an order identity; reconcile before retrying.")
        return OrderObservation(str(result["id"]), str(result.get("status", "NOT_REPORTED")),
            str(result.get("status", "NOT_REPORTED")), "woocommerce:orders",
            datetime.now(timezone.utc).isoformat())

    def get_fulfillment_status(self, external_order_id: str) -> OrderObservation:
        if not str(external_order_id).isdigit():
            raise CommerceWriteError("WooCommerce order ID must be numeric.")
        result = self._request("orders/" + str(external_order_id), "GET")
        if not isinstance(result, dict) or not result.get("id"):
            raise CommerceWriteError("WooCommerce order status was not independently observable.")
        return OrderObservation(str(result["id"]), str(result.get("status", "NOT_REPORTED")),
            str(result.get("status", "NOT_REPORTED")), "woocommerce:order-readback",
            datetime.now(timezone.utc).isoformat(),
            str(result.get("total")) if result.get("total") is not None else None,
            str(result.get("currency")) if result.get("currency") else None)

    def find_order_by_idempotency_key(self, idempotency_key: str) -> OrderObservation | None:
        if not idempotency_key.strip():
            raise CommerceWriteError("WooCommerce idempotency key is required for reconciliation.")
        path = "orders?" + urllib.parse.urlencode({"search": idempotency_key, "per_page": 100})
        result = self._request(path, "GET")
        if not isinstance(result, list):
            raise CommerceWriteError("WooCommerce idempotency search returned an invalid collection.")
        matches = []
        for order in result:
            if not isinstance(order, dict):
                continue
            metadata = order.get("meta_data", [])
            if any(isinstance(entry, dict) and entry.get("key") == "_mesa_idempotency_key"
                   and str(entry.get("value")) == idempotency_key for entry in metadata):
                matches.append(order)
        if len(matches) > 1:
            raise CommerceWriteError("Multiple WooCommerce orders share the MESA idempotency key; manual reconciliation is required.")
        if not matches:
            return None
        order = matches[0]
        if not order.get("id"):
            raise CommerceWriteError("WooCommerce idempotency search returned an order without an identity.")
        return OrderObservation(str(order["id"]), str(order.get("status", "NOT_REPORTED")),
            str(order.get("status", "NOT_REPORTED")), "woocommerce:idempotency-search",
            datetime.now(timezone.utc).isoformat())


class GenericOrderWebhookAdapter(CommerceOrderAdapter):
    def __init__(self, *, create_endpoint: str, status_endpoint_template: str,
                 bearer_token: str, http: _JsonHttp | None = None):
        self.create_endpoint, _ = validate_public_https_url(create_endpoint)
        if "{order_id}" not in status_endpoint_template:
            raise ValueError("Generic status endpoint must contain {order_id}.")
        self.status_template = status_endpoint_template
        self.token = bearer_token
        self.http = http or _JsonHttp()

    def create_order(self, command: OrderCommand) -> OrderObservation:
        result = self.http.request(self.create_endpoint, method="POST",
            headers={"Authorization": "Bearer " + self.token, "Content-Type": "application/json",
                     "Idempotency-Key": command.idempotency_key},
            body={"operation_id": command.operation_id, "merchant_id": command.merchant_id,
                  "buyer_id": command.buyer_id, "authorization_id": command.authorization_id,
                  "offer_id": command.offer_id, "source_reference": command.source_reference,
                  "quantity": command.quantity, "amount": command.amount,
                  "currency": command.currency, "description": command.description})
        if not isinstance(result, dict) or not result.get("order_id"):
            raise CommerceWriteError("Generic provider did not return an order identity.")
        return OrderObservation(str(result["order_id"]), str(result.get("status", "NOT_REPORTED")),
            str(result.get("fulfillment_status", "NOT_REPORTED")), "generic:create-webhook",
            datetime.now(timezone.utc).isoformat())

    def get_fulfillment_status(self, external_order_id: str) -> OrderObservation:
        url = self.status_template.replace("{order_id}", urllib.parse.quote(str(external_order_id), safe=""))
        normalized, _ = validate_public_https_url(url)
        result = self.http.request(normalized, method="GET",
            headers={"Authorization": "Bearer " + self.token, "Accept": "application/json"})
        if not isinstance(result, dict) or str(result.get("order_id")) != str(external_order_id):
            raise CommerceWriteError("Generic provider read-back did not match the requested order.")
        return OrderObservation(str(external_order_id), str(result.get("status", "NOT_REPORTED")),
            str(result.get("fulfillment_status", "NOT_REPORTED")), "generic:independent-status-read",
            datetime.now(timezone.utc).isoformat())


class CommerceWriteExecutor:
    """Fail-closed order write gate; intent is persisted before external side effects."""

    def __init__(self, *, dynamodb: Any, table_name: str,
                 authority_loader: Callable[[str, str], Mapping[str, Any]],
                 append_event: Callable[..., Any]):
        self.db, self.table = dynamodb, table_name
        self.authority_loader, self.append_event = authority_loader, append_event

    def create_order(self, *, command: OrderCommand, adapter: CommerceOrderAdapter) -> dict[str, Any]:
        authority = self.authority_loader(command.operation_id, command.authorization_id)
        provider = str(authority.get("provider", "")).lower()
        required_scope = "write_orders" if provider == "shopify" else "write" if provider == "woocommerce" else ""
        reasons = []
        if authority.get("operation_status") != "PAID" or authority.get("payment_status") != "PAID":
            reasons.append("OPERATION_NOT_PAID")
        if authority.get("authorization_active") is not True:
            reasons.append("BUYER_AUTHORIZATION_INACTIVE")
        if authority.get("merchant_consent_active") is not True:
            reasons.append("MERCHANT_WRITE_CONSENT_MISSING")
        if authority.get("write_execution_authorized") is not True:
            reasons.append("WRITE_EXECUTION_NOT_AUTHORIZED")
        if authority.get("store_connection_status") != "CONNECTED":
            reasons.append("STORE_CONNECTION_NOT_VERIFIED")
        if not required_scope or required_scope not in authority.get("verified_scopes", []):
            reasons.append("EFFECTIVE_WRITE_SCOPE_NOT_VERIFIED")
        if provider == "shopify" and authority.get("token_mode") != "offline":
            reasons.append("SHOPIFY_OFFLINE_TOKEN_REQUIRED")
        if authority.get("credential_valid") is not True:
            reasons.append("PROVIDER_CREDENTIAL_NOT_VERIFIED")
        if authority.get("merchant_id") != command.merchant_id or authority.get("buyer_id") != command.buyer_id:
            reasons.append("AUTHORITY_IDENTITY_MISMATCH")
        if reasons:
            self.append_event(operation_id=command.operation_id, event_type="COMMERCE_WRITE_BLOCKED",
                actor_id="agent:fulfillment_executor", payload={
                    "write_execution": "NOT_AUTHORIZED", "reasons": reasons,
                    "merchant_id": command.merchant_id, "provider": provider,
                    "authorization_id": command.authorization_id,
                })
            raise CommerceWriteError("Order write blocked: " + ",".join(reasons) + ".")
        try:
            unit_price, price_currency = adapter.get_item_price(command.source_reference)
            expected_total = Decimal(command.amount)
            observed_total = Decimal(unit_price) * command.quantity
        except (AttributeError, InvalidOperation, ValueError, TypeError) as exc:
            self.append_event(operation_id=command.operation_id, event_type="COMMERCE_PRICE_VERIFICATION_BLOCKED",
                actor_id="agent:fulfillment_executor", payload={
                    "reason": "PRE_WRITE_PRICE_NOT_INDEPENDENTLY_VERIFIABLE",
                    "write_execution": "NOT_AUTHORIZED",
                })
            raise CommerceWriteError("Order write blocked: provider price cannot be independently verified.") from exc
        if (not observed_total.is_finite() or not expected_total.is_finite()
            or observed_total != expected_total or price_currency.upper() != command.currency.upper()):
            self.append_event(operation_id=command.operation_id, event_type="COMMERCE_PRICE_MISMATCH",
                actor_id="provider:independent-catalog-read", payload={
                    "expected_total": command.amount, "observed_unit_price": unit_price,
                    "observed_total": str(observed_total), "expected_currency": command.currency,
                    "observed_currency": price_currency, "phase": "BEFORE_WRITE",
                    "write_execution": "NOT_AUTHORIZED",
                })
            raise CommerceWriteError("Order write blocked: independently observed provider price differs from the authorized amount.")
        key = "COMMERCE#ORDER#" + command.idempotency_key
        try:
            self.db.put_item(TableName=self.table, Item={
                "operation_id": {"S": command.operation_id}, "record_key": {"S": key},
                "idempotency_key": {"S": command.idempotency_key},
                "authorization_id": {"S": command.authorization_id},
                "merchant_id": {"S": command.merchant_id}, "buyer_id": {"S": command.buyer_id},
                "offer_id": {"S": command.offer_id},
                "source_reference": {"S": command.source_reference},
                "amount": {"S": command.amount}, "currency": {"S": command.currency},
                "status": {"S": "CREATE_PENDING"},
                "created_at": {"S": datetime.now(timezone.utc).isoformat()},
            }, ConditionExpression="attribute_not_exists(operation_id) AND attribute_not_exists(record_key)")
        except Exception as exc:
            raise CommerceWriteError("Order intent already exists or persistence is uncertain; reconcile instead of retrying.") from exc
        self.append_event(operation_id=command.operation_id, event_type="COMMERCE_ORDER_CREATE_REQUESTED",
            actor_id="agent:fulfillment_executor", payload={
                "merchant_id": command.merchant_id, "buyer_id": command.buyer_id,
                "authorization_id": command.authorization_id, "offer_id": command.offer_id,
                "source_reference": command.source_reference, "quantity": command.quantity,
                "amount": command.amount, "currency": command.currency,
                "idempotency_key": command.idempotency_key,
            })
        try:
            observation = adapter.create_order(command)
        except Exception as exc:
            self.db.update_item(TableName=self.table,
                Key={"operation_id": {"S": command.operation_id}, "record_key": {"S": key}},
                UpdateExpression="SET #status = :unknown",
                ExpressionAttributeNames={"#status": "status"},
                ExpressionAttributeValues={":unknown": {"S": "OUTCOME_UNKNOWN"}})
            raise CommerceWriteError("Order creation outcome unknown; perform independent provider read-back before retrying.") from exc
        try:
            readback = adapter.get_fulfillment_status(observation.external_order_id)
            if (readback.external_order_id != observation.external_order_id
                or readback.total_amount is None or readback.currency is None
                or Decimal(readback.total_amount) != expected_total
                or readback.currency.upper() != command.currency.upper()):
                raise CommerceWriteError("Post-write order total/currency differs from the authorized offer.")
        except Exception as exc:
            self.db.update_item(TableName=self.table,
                Key={"operation_id": {"S": command.operation_id}, "record_key": {"S": key}},
                UpdateExpression="SET #status = :mismatch",
                ExpressionAttributeNames={"#status": "status"},
                ExpressionAttributeValues={":mismatch": {"S": "PRICE_MISMATCH_OR_READBACK_UNKNOWN"}})
            self.append_event(operation_id=command.operation_id, event_type="COMMERCE_PRICE_VERIFICATION_FAILED",
                actor_id="provider:independent-order-readback", payload={
                    "external_order_id": observation.external_order_id,
                    "expected_total": command.amount, "expected_currency": command.currency,
                    "failure_class": type(exc).__name__, "write_execution": "NOT_AUTHORIZED",
                })
            raise CommerceWriteError("Order persisted externally but post-write price verification failed; manual reconciliation required.") from exc
        self.db.update_item(TableName=self.table,
            Key={"operation_id": {"S": command.operation_id}, "record_key": {"S": key}},
            UpdateExpression="SET #status = :created, external_order_id = :external, verified_total = :total, verified_currency = :currency",

            ExpressionAttributeNames={"#status": "status"},
            ExpressionAttributeValues={":created": {"S": "CREATED"},
                                       ":external": {"S": observation.external_order_id},
                                       ":total": {"S": readback.total_amount},
                                       ":currency": {"S": readback.currency}})
        self.append_event(operation_id=command.operation_id, event_type="COMMERCE_ORDER_CREATED",
            actor_id="provider:" + observation.source_reference, payload={
                "external_order_id": observation.external_order_id,
                "provider_status": observation.provider_status,
                "source_reference": observation.source_reference,
                "observed_at": observation.observed_at,
            })
        return {"status": "CREATED", "external_order_id": observation.external_order_id,
                "provider_status": observation.provider_status}

    def reconcile(self, *, operation_id: str, idempotency_key: str,
                  adapter: CommerceOrderAdapter) -> dict[str, Any]:
        key = "COMMERCE#ORDER#" + idempotency_key
        item = self.db.get_item(TableName=self.table, Key={
            "operation_id": {"S": operation_id}, "record_key": {"S": key},
        }, ConsistentRead=True).get("Item")
        if not item:
            raise CommerceWriteError("No persisted order intent exists to reconcile.")
        external = item.get("external_order_id", {}).get("S")
        if not external:
            lookup = getattr(adapter, "find_order_by_idempotency_key", None)
            if not callable(lookup):
                raise CommerceWriteError("Order identity is unknown; provider idempotency lookup is unavailable.")
            recovered = lookup(idempotency_key)
            if recovered is None:
                self.db.update_item(TableName=self.table,
                    Key={"operation_id": {"S": operation_id}, "record_key": {"S": key}},
                    UpdateExpression="SET #status = :unknown",
                    ExpressionAttributeNames={"#status": "status"},
                    ExpressionAttributeValues={":unknown": {"S": "OUTCOME_UNKNOWN"}})
                self.append_event(operation_id=operation_id, event_type="COMMERCE_ORDER_IDENTITY_NOT_OBSERVED",
                    actor_id="agent:fulfillment_executor", payload={
                        "idempotency_key": idempotency_key,
                        "epistemic_status": "UNKNOWN",
                        "retry_allowed": False,
                    })
                return {"status": "OUTCOME_UNKNOWN", "fulfillment_status": "UNKNOWN",
                        "epistemic_status": "UNKNOWN", "retry_allowed": False}
            external = recovered.external_order_id
            self.db.update_item(TableName=self.table,
                Key={"operation_id": {"S": operation_id}, "record_key": {"S": key}},
                UpdateExpression="SET #status = :recovered, external_order_id = :external",
                ExpressionAttributeNames={"#status": "status"},
                ExpressionAttributeValues={
                    ":recovered": {"S": "IDENTITY_RECOVERED"},
                    ":external": {"S": external},
                })
            self.append_event(operation_id=operation_id, event_type="COMMERCE_ORDER_IDENTITY_RECOVERED",
                actor_id="provider:" + recovered.source_reference, payload={
                    "external_order_id": external,
                    "idempotency_key": idempotency_key,
                    "observed_at": recovered.observed_at,
                    "epistemic_status": "OBSERVED",
                })
        observation = adapter.get_fulfillment_status(external)
        self.append_event(operation_id=operation_id, event_type="COMMERCE_FULFILLMENT_STATUS_OBSERVED",
            actor_id="provider:" + observation.source_reference, payload={
                "external_order_id": observation.external_order_id,
                "provider_status": observation.provider_status,
                "fulfillment_status": observation.fulfillment_status,
                "source_reference": observation.source_reference,
                "observed_at": observation.observed_at,
            })
        return {"external_order_id": observation.external_order_id,
                "provider_status": observation.provider_status,
                "fulfillment_status": observation.fulfillment_status,
                "epistemic_status": "OBSERVED"}


class GuardedCommerceFulfillmentAdapter:
    """Bridge commerce adapters into the existing paid/authorized FulfillmentExecutor."""

    def __init__(self, *, executor: CommerceWriteExecutor, provider_adapter: CommerceOrderAdapter,
                 operation_id: str, authorization_id: str, source_reference: str):
        self.executor = executor
        self.provider_adapter = provider_adapter
        self.operation_id = operation_id
        self.authorization_id = authorization_id
        self.source_reference = source_reference

    def create_fulfillment(self, command: Any) -> Any:
        from mesa.fulfillment import FulfillmentObservation
        order = OrderCommand(
            operation_id=command.operation_id, merchant_id=command.merchant_id,
            buyer_id=command.buyer_id, authorization_id=self.authorization_id,
            offer_id=command.offer_id, source_reference=self.source_reference,
            quantity=command.quantity, amount=command.amount, currency=command.currency,
            description=command.item_description, idempotency_key=command.idempotency_key,
        )
        result = self.executor.create_order(command=order, adapter=self.provider_adapter)
        return FulfillmentObservation(
            external_reference=result["external_order_id"],
            provider_status=result["provider_status"], source_reference="commerce:order-create",
            observed_at=datetime.now(timezone.utc),
            details={"commerce_order_status": result["status"]},
        )

    def reconcile_fulfillment(self, *, idempotency_key: str,
                              external_reference: str | None) -> Any:
        from mesa.fulfillment import FulfillmentObservation
        # A missing provider ID is precisely the ambiguous-outcome case. The
        # executor searches the provider's idempotency marker before any retry.
        result = self.executor.reconcile(
            operation_id=self.operation_id,
            idempotency_key=idempotency_key, adapter=self.provider_adapter,
        )
        return FulfillmentObservation(
            external_reference=result["external_order_id"],
            provider_status=result["fulfillment_status"],
            source_reference="commerce:independent-readback",
            observed_at=datetime.now(timezone.utc),
            details=result,
        )
