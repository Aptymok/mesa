from datetime import datetime, timezone

import pytest

from mesa.contracts import Actor
from mesa.merchant_accounts import (
    MerchantAccountAuthorizationError,
    authorize_merchant_payment_account,
)


class NoCall:
    def __getattr__(self, name):
        raise AssertionError("Invalid merchant identity must be rejected before persistence.")


def test_merchant_account_consent_requires_owner_bound_to_merchant():
    now = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)
    owner = Actor("owner-1", "merchant_owner", now, "verified-contact", "merchant-other")
    with pytest.raises(MerchantAccountAuthorizationError):
        authorize_merchant_payment_account(
            client=NoCall(),
            table_name="mesa-operation-events",
            merchant_id="merchant-1",
            merchant_owner=owner,
            consent_id="consent-1",
            bank_account_id="pey-account-1",
            declared_legal_name="Merchant Legal Name",
            source_reference="merchant-consent:1",
            authorized_at=now,
            now=now,
        )
