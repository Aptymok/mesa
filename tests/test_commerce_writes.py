from datetime import datetime, timezone
import pytest

from mesa.commerce_writes import (
    CommerceWriteError, CommerceWriteExecutor, OrderCommand, OrderObservation,
    ShopifyOrderAdapter, WooCommerceOrderAdapter, GenericOrderWebhookAdapter,
)


class DB:
    def __init__(self): self.items = {}
    def put_item(self, **kwargs):
        item = kwargs["Item"]
        key = (item["operation_id"]["S"], item["record_key"]["S"])
        if key in self.items: raise RuntimeError("duplicate")
        self.items[key] = item
    def get_item(self, **kwargs):
        key = (kwargs["Key"]["operation_id"]["S"], kwargs["Key"]["record_key"]["S"])
        return {"Item": self.items.get(key)}
    def update_item(self, **kwargs):
        key = (kwargs["Key"]["operation_id"]["S"], kwargs["Key"]["record_key"]["S"])
        item = self.items[key]
        vals = kwargs["ExpressionAttributeValues"]
        for k, v in vals.items():
            if k in {":unknown", ":created", ":recovered"}: item["status"] = v
            if k == ":external": item["external_order_id"] = v


class Adapter:
    def get_item_price(self, source_reference):
        return ("62.50", "MXN")
    def create_order(self, command):
        return OrderObservation("provider-order-1", "PENDING", "UNFULFILLED",
                                 "provider:create", datetime.now(timezone.utc).isoformat())
    def get_fulfillment_status(self, external_order_id):
        assert external_order_id == "provider-order-1"
        return OrderObservation(external_order_id, "PROCESSING", "SHIPPED",
                                 "provider:independent-read", datetime.now(timezone.utc).isoformat(),
                                 "125.00", "MXN")


def command():
    return OrderCommand("op-1", "merchant-1", "buyer-1", "auth-1", "offer-1",
                        "42", 2, "125.00", "MXN", "Observed product",
                        "idempotency-key-1")


def authority(**overrides):
    result = {"operation_status": "PAID", "payment_status": "PAID",
              "authorization_active": True, "merchant_consent_active": True,
              "store_connection_status": "CONNECTED", "verified_scopes": ["orders.create"],
              "merchant_id": "merchant-1", "buyer_id": "buyer-1", "provider": "woocommerce",
              "write_execution_authorized": True, "credential_valid": True,
              "verified_scopes": ["write"], "token_mode": "consumer_key_read_write"}
    result.update(overrides)
    return result


def test_commerce_order_requires_all_independent_authority_gates():
    db = DB()
    service = CommerceWriteExecutor(dynamodb=db, table_name="mesa",
        authority_loader=lambda op, auth: authority(merchant_consent_active=False),
        append_event=lambda **kwargs: None)
    with pytest.raises(CommerceWriteError, match="blocked"):
        service.create_order(command=command(), adapter=Adapter())
    assert db.items == {}


def test_commerce_order_creation_and_independent_fulfillment_readback_are_traced():
    db, events = DB(), []
    service = CommerceWriteExecutor(dynamodb=db, table_name="mesa",
        authority_loader=lambda op, auth: authority(),
        append_event=lambda **event: events.append(event))
    created = service.create_order(command=command(), adapter=Adapter())
    assert created["external_order_id"] == "provider-order-1"
    observed = service.reconcile(operation_id="op-1", idempotency_key="idempotency-key-1",
                                 adapter=Adapter())
    assert observed["fulfillment_status"] == "SHIPPED"
    assert observed["epistemic_status"] == "OBSERVED"
    assert [e["event_type"] for e in events] == [
        "COMMERCE_ORDER_CREATE_REQUESTED", "COMMERCE_ORDER_CREATED",
        "COMMERCE_FULFILLMENT_STATUS_OBSERVED",
    ]


def test_unknown_order_outcome_is_not_retried_blindly():
    class Timeout:
        def get_item_price(self, source_reference): return ("62.50", "MXN")
        def create_order(self, command): raise TimeoutError("unknown provider response")
        def get_fulfillment_status(self, order_id): raise AssertionError("no order ID known")
    db = DB()
    service = CommerceWriteExecutor(dynamodb=db, table_name="mesa",
        authority_loader=lambda op, auth: authority(), append_event=lambda **kwargs: None)
    with pytest.raises(CommerceWriteError, match="unknown"):
        service.create_order(command=command(), adapter=Timeout())
    item = next(iter(db.items.values()))
    assert item["status"]["S"] == "OUTCOME_UNKNOWN"
    with pytest.raises(CommerceWriteError, match="identity is unknown"):
        service.reconcile(operation_id="op-1", idempotency_key="idempotency-key-1", adapter=Timeout())


class FakeHttp:
    def __init__(self, responses): self.responses, self.calls = list(responses), []
    def request(self, url, *, method, headers, body=None):
        self.calls.append((url, method, headers, body))
        return self.responses.pop(0)


def test_unknown_order_identity_is_recovered_by_provider_idempotency_lookup_before_any_retry():
    class Recoverable:
        def __init__(self): self.created = 0; self.lookups = 0
        def get_item_price(self, source_reference): return ("62.50", "MXN")
        def create_order(self, command):
            self.created += 1
            raise TimeoutError("provider accepted but response was lost")
        def find_order_by_idempotency_key(self, key):
            self.lookups += 1
            assert key == "idempotency-key-1"
            return OrderObservation("provider-order-recovered", "PENDING", "UNFULFILLED",
                                    "provider:idempotency-search", datetime.now(timezone.utc).isoformat())
        def get_fulfillment_status(self, order_id):
            assert order_id == "provider-order-recovered"
            return OrderObservation(order_id, "PROCESSING", "SHIPPED",
                                    "provider:readback", datetime.now(timezone.utc).isoformat())
    db, events, adapter = DB(), [], Recoverable()
    service = CommerceWriteExecutor(dynamodb=db, table_name="mesa",
        authority_loader=lambda op, auth: authority(), append_event=lambda **event: events.append(event))
    with pytest.raises(CommerceWriteError, match="unknown"):
        service.create_order(command=command(), adapter=adapter)
    observed = service.reconcile(operation_id="op-1", idempotency_key="idempotency-key-1", adapter=adapter)
    assert observed["external_order_id"] == "provider-order-recovered"
    assert observed["fulfillment_status"] == "SHIPPED"
    assert adapter.created == 1
    assert adapter.lookups == 1
    assert [event["event_type"] for event in events][-2:] == [
        "COMMERCE_ORDER_IDENTITY_RECOVERED", "COMMERCE_FULFILLMENT_STATUS_OBSERVED",
    ]


def test_unknown_order_identity_remains_blocked_when_provider_search_finds_nothing():
    class NotFound:
        def get_item_price(self, source_reference): return ("62.50", "MXN")
        def create_order(self, command): raise TimeoutError("unknown")
        def find_order_by_idempotency_key(self, key): return None
        def get_fulfillment_status(self, order_id): raise AssertionError("no identity")
    db = DB()
    service = CommerceWriteExecutor(dynamodb=db, table_name="mesa",
        authority_loader=lambda op, auth: authority(), append_event=lambda **kwargs: None)
    with pytest.raises(CommerceWriteError, match="unknown"):
        service.create_order(command=command(), adapter=NotFound())
    result = service.reconcile(operation_id="op-1", idempotency_key="idempotency-key-1", adapter=NotFound())
    assert result["status"] == "OUTCOME_UNKNOWN"
    assert result["retry_allowed"] is False


def test_shopify_order_adapter_uses_observed_variant_and_reads_status_independently():
    http = FakeHttp([
        {"data": {"orderCreate": {"order": {"id": "gid://shopify/Order/7",
            "name": "#7", "displayFinancialStatus": "PENDING",
            "displayFulfillmentStatus": "UNFULFILLED"}, "userErrors": []}}},
        {"data": {"order": {"id": "gid://shopify/Order/7",
            "displayFinancialStatus": "PAID", "displayFulfillmentStatus": "FULFILLED",
            "totalPriceSet": {"shopMoney": {"amount": "125.00", "currencyCode": "MXN"}}}}},
    ])
    adapter = ShopifyOrderAdapter(shop_domain="shop.myshopify.com", access_token="token", http=http)
    created = adapter.create_order(command())
    observed = adapter.get_fulfillment_status(created.external_order_id)
    assert observed.fulfillment_status == "FULFILLED"
    assert http.calls[0][3]["variables"]["order"]["lineItems"][0]["variantId"] == "42"


def test_woocommerce_and_generic_adapters_use_provider_id_and_idempotency_contracts():
    wc_http = FakeHttp([
        {"id": 12, "status": "pending"},
        {"id": 12, "status": "completed", "total": "125.00", "currency": "MXN"},
    ])
    wc = WooCommerceOrderAdapter(store_url="https://shop.example.com",
        consumer_key="ck", consumer_secret="cs", http=wc_http)
    order = wc.create_order(command())
    assert order.external_order_id == "12"
    assert wc.get_fulfillment_status("12").fulfillment_status == "completed"
    assert wc_http.calls[0][3]["meta_data"][0]["value"] == "idempotency-key-1"

    generic_http = FakeHttp([
        {"order_id": "ext-1", "status": "accepted", "fulfillment_status": "queued"},
        {"order_id": "ext-1", "status": "accepted", "fulfillment_status": "delivered"},
    ])
    generic = GenericOrderWebhookAdapter(create_endpoint="https://api.example.com/orders",
        status_endpoint_template="https://api.example.com/orders/{order_id}",
        bearer_token="token", http=generic_http)
    assert generic.create_order(command()).external_order_id == "ext-1"
    assert generic.get_fulfillment_status("ext-1").fulfillment_status == "delivered"



def test_write_is_blocked_and_passported_when_effective_consent_or_scope_is_missing():
    db, events = DB(), []
    service = CommerceWriteExecutor(dynamodb=db, table_name="mesa",
        authority_loader=lambda op, auth: authority(write_execution_authorized=False, verified_scopes=[]),
        append_event=lambda **event: events.append(event))
    with pytest.raises(CommerceWriteError, match="WRITE_EXECUTION_NOT_AUTHORIZED"):
        service.create_order(command=command(), adapter=Adapter())
    assert db.items == {}
    assert events[0]["event_type"] == "COMMERCE_WRITE_BLOCKED"
    assert events[0]["payload"]["write_execution"] == "NOT_AUTHORIZED"


def test_price_mismatch_blocks_before_external_order_creation():
    class PriceMismatch(Adapter):
        def __init__(self): self.created = 0
        def get_item_price(self, source_reference): return ("63.00", "MXN")
        def create_order(self, command):
            self.created += 1
            raise AssertionError("must not create")
    adapter, events = PriceMismatch(), []
    service = CommerceWriteExecutor(dynamodb=DB(), table_name="mesa",
        authority_loader=lambda op, auth: authority(), append_event=lambda **event: events.append(event))
    with pytest.raises(CommerceWriteError, match="price"):
        service.create_order(command=command(), adapter=adapter)
    assert adapter.created == 0
    assert events[-1]["event_type"] == "COMMERCE_PRICE_MISMATCH"
