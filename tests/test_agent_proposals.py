from datetime import datetime, timedelta, timezone

from mesa.agent_proposals import build_agent_proposal


def test_agent_proposal_uses_observed_catalog_and_existing_authority_without_executing_it():
    now = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)
    proposal = build_agent_proposal(
        operation_id="op-123",
        state={
            "merchant_id": "merchant-1",
            "request_item_query": "papel bond",
            "request_quantity": "3",
            "request_currency": "MXN",
        },
        events=[{
            "event_type": "CATALOG_OBSERVATIONS",
            "occurred_at": now.isoformat(),
            "payload": {"items": [{
                "merchant_id": "merchant-1",
                "source_reference": "shopify:product:77",
                "title": "Papel bond carta",
                "price_amount": "120.00",
                "currency": "MXN",
            }]},
        }],
        buyer_authorizations=[{
            "authorization_id": "auth-1", "offer_id": "offer-1",
        }],
        buyer_authorization_revocations=[],
        merchant_consent={
            "consent_id": "consent-1", "merchant_id": "merchant-1",
            "bank_account_id": "pey-account-1", "declared_legal_name": "Comercial Uno",
        },
        merchant_consent_revocation=None,
        now=now,
    )
    assert proposal["offer"]["operation_id"] == "op-123"
    assert proposal["offer"]["source_reference"] == "shopify:product:77"
    assert proposal["offer"]["description"] == "Papel bond carta"
    assert proposal["offer"]["quantity"] == 3
    assert proposal["offer"]["amount"] == "360.00"
    assert proposal["offer"]["currency"] == "MXN"
    assert datetime.fromisoformat(proposal["offer"]["expires_at"]) == now + timedelta(minutes=30)
    assert proposal["offer"]["idempotency_reference"].startswith("mesa-")
    assert proposal["payment"]["buyer_authorization_id"] == "auth-1"
    assert proposal["payment"]["merchant_account_consent_id"] == "consent-1"
    assert proposal["payment"]["merchant_id"] == "merchant-1"
    assert len(proposal["payment"]["payment_reference"]) == 7
    assert proposal["payment"]["payment_reference"].isdigit()
    assert len(proposal["payment"]["payment_concept"]) <= 40
    assert proposal["payment"]["bank_account_id"] == "pey-account-1"
    assert proposal["human_confirmation_required"] is True
    assert proposal["execution_performed"] is False


def test_agent_proposal_does_not_invent_offer_without_persisted_catalog_observation():
    proposal = build_agent_proposal(
        operation_id="op-404", state={"request_quantity": "2", "request_currency": "MXN"},
        events=[], buyer_authorizations=[], buyer_authorization_revocations=[],
        merchant_consent={}, merchant_consent_revocation=None,
    )
    assert proposal["offer"] is None
    assert proposal["payment"]["buyer_authorization_id"] is None


def test_agent_proposal_does_not_prefill_expired_or_revoked_authorization():
    now = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)
    proposal = build_agent_proposal(
        operation_id="op-expired", state={"request_quantity": "1", "request_currency": "MXN"},
        events=[], buyer_authorizations=[
            {"authorization_id": "expired", "expires_at": "2026-12-09T11:59:00+00:00"},
            {"authorization_id": "revoked", "expires_at": "2026-12-09T13:00:00+00:00"},
        ],
        buyer_authorization_revocations=[{"authorization_id": "revoked"}],
        merchant_consent={}, merchant_consent_revocation=None, now=now,
    )
    assert proposal["payment"]["buyer_authorization_id"] is None
    assert proposal["payment"]["payment_reference"] is None
