from datetime import datetime, timezone

import pytest

from mesa.auth import AuthenticationError, actor_from_apigateway_event


def gateway_event(claims):
    return {"requestContext": {"authorizer": {"claims": claims}}}


def base_claims():
    return {
        "sub": "cognito-user-1",
        "email": "buyer@example.test",
        "email_verified": "true",
        "auth_time": "1796493600",
    }


def test_verified_cognito_user_without_merchant_group_is_buyer():
    actor = actor_from_apigateway_event(gateway_event(base_claims()))
    assert actor.actor_id == "cognito-user-1"
    assert actor.role == "buyer"
    assert actor.identity_provider == "cognito"
    assert actor.organization_id is None


def test_merchant_owner_requires_admin_assigned_merchant_binding():
    claims = base_claims()
    claims["cognito:groups"] = ["merchant_owners"]
    claims["custom:merchant_id"] = "merchant-1"
    actor = actor_from_apigateway_event(gateway_event(claims))
    assert actor.role == "merchant_owner"
    assert actor.organization_id == "merchant-1"


def test_unverified_email_is_rejected():
    claims = base_claims()
    claims["email_verified"] = "false"
    with pytest.raises(AuthenticationError):
        actor_from_apigateway_event(gateway_event(claims))


def test_merchant_owner_without_admin_binding_is_rejected():
    claims = base_claims()
    claims["cognito:groups"] = ["merchant_owners"]
    with pytest.raises(AuthenticationError):
        actor_from_apigateway_event(gateway_event(claims))


def test_one_account_can_hold_buyer_and_merchant_owner_roles():
    claims = base_claims()
    claims["cognito:groups"] = ["buyers", "merchant_owners"]
    claims["custom:merchant_id"] = "merchant-1"
    actor = actor_from_apigateway_event(gateway_event(claims))
    assert actor.has_role("buyer")
    assert actor.has_role("merchant_owner")
    assert actor.organization_id == "merchant-1"
