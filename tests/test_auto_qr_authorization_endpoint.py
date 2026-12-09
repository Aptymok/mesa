from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from uuid import NAMESPACE_URL, uuid5

import pytest

from mesa import api
from mesa.contracts import Actor
from mesa.qr_workflow import QrCreationConflict


class EndpointDynamo:
    def __init__(self, consent=True, mismatch=False, intent_status=""):
        now = datetime.now(timezone.utc)
        self.items = {
            ("op-1", "STATE"): {"buyer_id": {"S": "buyer-1"}},
            ("op-1", "OFFER#offer-1"): {
                "offer_status": {"S": "CONFIRMED_BY_MERCHANT"},
                "merchant_id": {"S": "merchant-1"},
                "amount": {"S": "125.00"}, "currency": {"S": "MXN"},
                "description": {"S": "Food order"}, "source_reference": {"S": "merchant:offer"},
                "created_at": {"S": (now - timedelta(minutes=1)).isoformat()},
                "expires_at": {"S": (now + timedelta(minutes=20)).isoformat()},
            },
            ("op-1", "PAYMENT#INTENT"): {"intent_status": {"S": intent_status}, "authorization_id": {"S": str(uuid5(NAMESPACE_URL, "mesa:buyer-payment:op-1:offer-1:buyer-1"))}} if intent_status else {},
        }
        self.consents = []
        if consent:
            self.consents.append({
                "consent_id": {"S": "consent-1"}, "owner_actor_id": {"S": "owner-1"},
                "owner_verified_at": {"S": (now - timedelta(minutes=2)).isoformat()},
                "operation_id_scope": {"S": "op-1"}, "offer_id_scope": {"S": "offer-1"},
                "authorized_amount": {"S": "125.00" if not mismatch else "124.00"},
                "authorized_currency": {"S": "MXN"}, "expires_at": {"S": (now + timedelta(minutes=8)).isoformat()},
            })

    def get_item(self, **kwargs):
        key = kwargs["Key"]
        item = self.items.get((key["operation_id"]["S"], key["record_key"]["S"]))
        return {"Item": item} if item else {}

    def query(self, **kwargs):
        return {"Items": self.consents}


def setup_endpoint(monkeypatch, db, qr_side_effect=None):
    now = datetime.now(timezone.utc)
    buyer = Actor("buyer-1", "buyer", now - timedelta(minutes=1), "verified-contact")
    monkeypatch.setattr(api, "actor_from_apigateway_event", lambda event: buyer)
    monkeypatch.setattr(api, "persist_payment_authorization", lambda **kwargs: None)
    monkeypatch.setattr(api, "_advance_operation_state", lambda **kwargs: None)
    captured = {}

    def create_qr(**kwargs):
        captured.update(kwargs)
        if qr_side_effect:
            raise qr_side_effect
        return SimpleNamespace(qr_id="pey-qr-1", qr_string="codi://qr")

    monkeypatch.setattr(api, "create_authorized_qr", create_qr)
    event = {
        "pathParameters": {"operationId": "op-1", "offerId": "offer-1"},
        "body": json.dumps({
            "purpose": "Food order",
            "expires_at": (now + timedelta(minutes=7)).isoformat(),
        }),
    }
    return event, captured


def test_buyer_authorization_endpoint_issues_qr_from_persisted_consent_without_owner_session(monkeypatch):
    db = EndpointDynamo()
    event, captured = setup_endpoint(monkeypatch, db)
    response = api.create_buyer_payment_authorization_endpoint(
        event, dynamodb=db, table_name="mesa", pey=object()
    )
    body = json.loads(response["body"])
    assert response["statusCode"] == 201
    assert body["qr_issuance"]["status"] == "QR_CREATED"
    assert captured["merchant_owner_actor_id"] == "owner-1"
    assert "merchant_owner" not in captured
    assert captured["merchant_account_consent_id"] == "consent-1"


@pytest.mark.parametrize("consent,mismatch", [(False, False), (True, True)])
def test_buyer_authorization_endpoint_blocks_missing_or_mismatched_merchant_consent(monkeypatch, consent, mismatch):
    db = EndpointDynamo(consent=consent, mismatch=mismatch)
    event, captured = setup_endpoint(monkeypatch, db)
    response = api.create_buyer_payment_authorization_endpoint(
        event, dynamodb=db, table_name="mesa", pey=object()
    )
    body = json.loads(response["body"])
    assert response["statusCode"] == 201
    assert body["qr_issuance"]["status"] == "BLOCKED_MERCHANT_CONSENT_NOT_FOUND"
    assert captured == {}


def test_buyer_authorization_endpoint_preserves_unknown_provider_outcome_without_retry(monkeypatch):
    db = EndpointDynamo(intent_status="CREATION_UNKNOWN")
    event, captured = setup_endpoint(
        monkeypatch, db, qr_side_effect=QrCreationConflict("outcome unknown")
    )
    response = api.create_buyer_payment_authorization_endpoint(
        event, dynamodb=db, table_name="mesa", pey=object()
    )
    body = json.loads(response["body"])
    assert response["statusCode"] == 201
    assert body["qr_issuance"]["status"] == "CREATION_UNKNOWN"
    assert body["qr_issuance"]["idempotent_replay"] is True
    assert captured == {}



def test_buyer_authorization_endpoint_replays_existing_qr_without_second_provider_call(monkeypatch):
    db = EndpointDynamo(intent_status="QR_CREATED")
    db.items[("op-1", "PAYMENT#INTENT")].update({
        "qr_id": {"S": "pey-qr-1"}, "qr_string": {"S": "codi://qr"},
    })
    event, captured = setup_endpoint(monkeypatch, db)
    response = api.create_buyer_payment_authorization_endpoint(
        event, dynamodb=db, table_name="mesa", pey=object()
    )
    body = json.loads(response["body"])
    assert response["statusCode"] == 201
    assert body["qr_issuance"]["status"] == "QR_CREATED"
    assert body["qr_issuance"]["idempotent_replay"] is True
    assert body["qr_issuance"]["qr_id"] == "pey-qr-1"
    assert captured == {}
