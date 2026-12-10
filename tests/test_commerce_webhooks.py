import base64, hashlib, hmac, json
import pytest
from mesa.commerce_webhooks import CommerceWebhookError, CommerceWebhookProcessor
from mesa.commerce_writes import OrderObservation


class DB:
    class Exceptions:
        class ConditionalCheckFailedException(Exception): pass
    exceptions = Exceptions()
    def __init__(self): self.items={}
    def get_item(self, **kw):
        key=(kw["Key"]["operation_id"]["S"],kw["Key"]["record_key"]["S"])
        return {"Item":self.items.get(key)}
    def put_item(self, **kw):
        item=kw["Item"];key=(item["operation_id"]["S"],item["record_key"]["S"])
        if key in self.items: raise self.exceptions.ConditionalCheckFailedException()
        self.items[key]=item
    def update_item(self, **kw):
        key=(kw["Key"]["operation_id"]["S"],kw["Key"]["record_key"]["S"])
        self.items[key]["classification"]=kw["ExpressionAttributeValues"][":verified"]
        self.items[key]["readback_status"]=kw["ExpressionAttributeValues"][":status"]


class Adapter:
    def get_fulfillment_status(self, order_id):
        return OrderObservation(order_id,"PAID","FULFILLED","provider:readback","2026-12-10T00:00:00+00:00","125.00","MXN")


def test_commerce_webhook_requires_merchant_match_and_persists_verified_readback():
    db=DB();db.items[("op-1","STATE")]={"merchant_id":{"S":"merchant-1"}}
    events=[]
    processor=CommerceWebhookProcessor(dynamodb=db,table_name="mesa",
        secret_loader=lambda merchant,provider:"secret",
        adapter_loader=lambda merchant,provider:Adapter(),
        append_event=lambda **event:events.append(event))
    body=json.dumps({"id":123,"note":"MESA operation op-1"}).encode()
    sig=base64.b64encode(hmac.new(b"secret",body,hashlib.sha256).digest()).decode()
    result=processor.process(provider="shopify",merchant_id="merchant-1",raw_body=body,
        headers={"X-Shopify-Hmac-Sha256":sig,"X-Shopify-Webhook-Id":"delivery-1"})
    assert result["status"]=="READBACK_VERIFIED"
    assert events[0]["event_type"]=="COMMERCE_WEBHOOK_READBACK_VERIFIED"
    again=processor.process(provider="shopify",merchant_id="merchant-1",raw_body=body,
        headers={"X-Shopify-Hmac-Sha256":sig,"X-Shopify-Webhook-Id":"delivery-1"})
    assert again["status"]=="DUPLICATE_VERIFIED"


def test_commerce_webhook_rejects_operation_for_another_merchant():
    db=DB();db.items[("op-1","STATE")]={"merchant_id":{"S":"merchant-other"}}
    processor=CommerceWebhookProcessor(dynamodb=db,table_name="mesa",
        secret_loader=lambda merchant,provider:"secret",
        adapter_loader=lambda merchant,provider:Adapter(),append_event=lambda **event:None)
    body=json.dumps({"id":123,"note":"MESA operation op-1"}).encode()
    sig=base64.b64encode(hmac.new(b"secret",body,hashlib.sha256).digest()).decode()
    with pytest.raises(CommerceWebhookError,match="does not belong"):
        processor.process(provider="shopify",merchant_id="merchant-1",raw_body=body,
            headers={"X-Shopify-Hmac-Sha256":sig,"X-Shopify-Webhook-Id":"delivery-1"})
