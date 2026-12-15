"""API Gateway Lambda entry point for health and signed Pey QR webhooks."""
from __future__ import annotations

import base64
import binascii
import json
import hashlib
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from uuid import NAMESPACE_URL, uuid4, uuid5
import os
import re
from dataclasses import asdict
from typing import Any, Mapping

from mesa.auth import AuthenticationError, actor_from_apigateway_event
from mesa.cors import apply_request_cors, default_cors_headers
from mesa.passport import OperationNotFound, build_operation_passport
from mesa.participant_workspace import profile_endpoint, merchant_sales_endpoint
from mesa.personal_payments import personal_payments_endpoint, reconcile_personal_webhook
from mesa.reality_controls import persist_passport_access_audit, sanitize_trace
from mesa.operation_creation import OperationCreationConflict, OperationInputError, create_buyer_operation
from mesa.merchant_offers import MerchantOfferError, create_merchant_offer
from mesa.contracts import Actor, Offer, PaymentAuthorization
from mesa.agent_runtime import AgentRuntime, OpenAICompatibleGateway, persist_agent_run
from mesa.operation_state import TransitionRejected, transition_operation_state
from mesa.evidence_vault import EvidenceVault, EvidenceVaultError
from mesa.fulfillment import FulfillmentExecutor, FulfillmentError
from mesa.merchant_write_authority import MerchantWriteAuthority, MerchantWriteAuthorityError
from mesa.commerce_writes import CommerceWriteExecutor, ShopifyOrderAdapter, WooCommerceOrderAdapter
from mesa.commerce_webhooks import CommerceWebhookProcessor, CommerceWebhookError
from mesa.passport_events import append_operation_event
from mesa.connector_hub import ConnectorHub, ConnectorError, discover_connector_url
from mesa.payment_authorizations import BuyerAuthorizationError, load_active_payment_authorization, persist_payment_authorization, revoke_payment_authorization
from mesa.merchant_accounts import MerchantAccountAuthorizationError, authorize_merchant_payment_account, revoke_merchant_payment_account
from mesa.qr_workflow import QrCreationConflict, create_authorized_qr
from mesa.payments import PaymentMismatch, record_verified_payment
from mesa.pey_client import PeyClient
from mesa.pey_normalizer import PeyPayloadError, normalize_qr_payment
from mesa.webhook_receipts import get_webhook_receipt_classification, persist_webhook_receipt
from mesa.product_discovery import ProductDiscoveryError, discover_products
from mesa.needs_api import (create_need_endpoint, change_need_criticality_endpoint, complete_need_endpoint,
                            record_need_search_result_endpoint, list_needs_endpoint, coordinate_need_endpoint, get_need_passport_endpoint)
from mesa.product_evidence_api import observatory_endpoint, publish_endpoint, public_endpoint, revoke_public_endpoint
from mesa.webhooks import (
    WebhookVerificationError,
    api_gateway_raw_body,
    verify_standard_webhook,
)


def _response(status: int, payload: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "statusCode": status,
        "headers": {
            "content-type": "application/json",
            "cache-control": "no-store",
            **default_cors_headers(),
        },
        "body": json.dumps(payload, separators=(",", ":"), ensure_ascii=False),
    }


def _secret_value(secrets_client: Any, secret_arn: str) -> str:
    if not secret_arn:
        raise RuntimeError("Required secret ARN is not configured.")
    response = secrets_client.get_secret_value(SecretId=secret_arn)
    value = response.get("SecretString")
    if not isinstance(value, str) or not value:
        raise RuntimeError("Required secret is missing or empty.")
    return value


_OPERATION_STATE_ORDER = (
    "REQUESTED", "IN_RESEARCH", "OFFERED", "AUTHORIZED",
    "IN_EXECUTION", "PAID", "IN_FULFILLMENT", "COMPLETED",
)


def _advance_operation_state(
    *, dynamodb: Any, table_name: str, operation_id: str,
    actor: Actor, target_state: str, evidence: Mapping[str, Any] | None = None,
) -> dict[str, str] | None:
    """Idempotently advance one adjacent state; never skip a lifecycle gate."""
    state = dynamodb.get_item(
        TableName=table_name,
        Key={"operation_id": {"S": operation_id}, "record_key": {"S": "STATE"}},
        ConsistentRead=True,
    ).get("Item")
    if not state:
        raise TransitionRejected("Operation state is not observed.")
    current = state.get("operation_status", {}).get("S", "")
    if current not in _OPERATION_STATE_ORDER or target_state not in _OPERATION_STATE_ORDER:
        raise TransitionRejected("Operation state is outside the lifecycle contract.")
    if _OPERATION_STATE_ORDER.index(current) >= _OPERATION_STATE_ORDER.index(target_state):
        return None
    return transition_operation_state(
        client=dynamodb, table_name=table_name, operation_id=operation_id,
        actor=actor, target_state=target_state, evidence=evidence,
    )


def process_pey_webhook(
    event: Mapping[str, Any],
    *,
    dynamodb: Any,
    pey: PeyClient,
    webhook_secret: str,
    table_name: str,
    secrets_client: Any = None,
) -> dict[str, Any]:
    """Verify, read back, classify, and durably receipt a Pey webhook before ACK."""
    try:
        raw_body = api_gateway_raw_body(event)
        headers = event.get("headers")
        if not isinstance(headers, Mapping):
            raise WebhookVerificationError("Webhook headers are missing.")
        verified = verify_standard_webhook(
            raw_body=raw_body,
            headers=headers,
            secret=webhook_secret,
        )
    except WebhookVerificationError:
        return _response(401, {"error": "invalid_webhook_signature_or_freshness"})

    try:
        payload = json.loads(raw_body)
    except (UnicodeDecodeError, json.JSONDecodeError):
        return _response(400, {"error": "invalid_json_body"})
    if not isinstance(payload, dict):
        return _response(400, {"error": "webhook_body_must_be_object"})

    event_type = payload.get("type")
    if not isinstance(event_type, str) or not event_type:
        return _response(400, {"error": "missing_event_type"})

    if event_type != "codi.qr.payment_received":
        try:
            persist_webhook_receipt(
                client=dynamodb,
                table_name=table_name,
                partition_id="SYSTEM#PEY",
                webhook_id=verified.webhook_id,
                body_sha256=verified.body_sha256,
                event_type=event_type,
                classification="IGNORED_UNSUPPORTED",
            )
        except Exception:
            return _response(500, {"error": "webhook_receipt_persistence_failed"})
        return _response(200, {"accepted": True, "classification": "IGNORED_UNSUPPORTED"})

    metadata = payload.get("metadata")
    external = metadata.get("externalMetadata") if isinstance(metadata, dict) else None
    custom = external if isinstance(external, dict) else metadata
    if isinstance(custom, dict) and custom.get("mesaPurpose") in {"PERSONAL_COLLECTION", "LINKED_ACCOUNT_TEST"}:
        # Signature was verified above. Never use the global API key to
        # reconcile a private participant request: resolve its saved scope.
        if secrets_client is None:
            return _response(503, {"error": "personal_webhook_account_store_unavailable"})
        return reconcile_personal_webhook(payload, custom, dynamodb=dynamodb, table_name=table_name, secrets_client=secrets_client)
    operation_id = metadata.get("mesaOperationId") if isinstance(metadata, dict) else None
    transaction_id = payload.get("transactionId")
    qr_id = payload.get("codiQrId")
    if not all(isinstance(value, str) and value for value in (operation_id, transaction_id, qr_id)):
        try:
            persist_webhook_receipt(
                client=dynamodb,
                table_name=table_name,
                partition_id="SYSTEM#PEY",
                webhook_id=verified.webhook_id,
                body_sha256=verified.body_sha256,
                event_type=event_type,
                classification="UNROUTED_REVIEW_REQUIRED",
                details={"reason": "missing_operation_or_payment_identity"},
            )
        except Exception:
            return _response(500, {"error": "webhook_receipt_persistence_failed"})
        return _response(200, {"accepted": True, "classification": "UNROUTED_REVIEW_REQUIRED"})

    try:
        prior_classification = get_webhook_receipt_classification(
            client=dynamodb,
            table_name=table_name,
            partition_id=operation_id,
            webhook_id=verified.webhook_id,
            body_sha256=verified.body_sha256,
        )
        if prior_classification:
            return _response(200, {"accepted": True, "classification": prior_classification})

        state = dynamodb.get_item(
            TableName=table_name,
            Key={
                "operation_id": {"S": operation_id},
                "record_key": {"S": "STATE"},
            },
            ConsistentRead=True,
        ).get("Item")
        if not state:
            raise RuntimeError("Operation state is not yet available.")
        merchant_id = state.get("merchant_id", {}).get("S")
        bank_account_id = state.get("merchant_bank_account_id", {}).get("S")
        if not isinstance(merchant_id, str) or not merchant_id:
            raise RuntimeError("Operation merchant identity is missing.")
        if not isinstance(bank_account_id, str) or not bank_account_id:
            raise RuntimeError("Operation merchant bank-account identity is missing.")

        transaction = pey.get_transaction(transaction_id)
        normalized = normalize_qr_payment(
            payload,
            transaction,
            operation_id=operation_id,
            merchant_id=merchant_id,
            expected_bank_account_id=bank_account_id,
        )
        result = record_verified_payment(
            client=dynamodb,
            table_name=table_name,
            payment=normalized,
        )
        now = datetime.now(timezone.utc)
        provider_actor = Actor(
            actor_id=f"pey:{verified.webhook_id}", role="payment_provider",
            verified_at=now, contact_reference="signed-webhook",
            identity_provider="pey:webhook", roles=frozenset({"payment_provider"}),
        )
        _advance_operation_state(
            dynamodb=dynamodb, table_name=table_name, operation_id=operation_id,
            actor=provider_actor, target_state="PAID",
            evidence={"transaction_id": transaction_id},
        )
        persist_webhook_receipt(
            client=dynamodb,
            table_name=table_name,
            partition_id=operation_id,
            webhook_id=verified.webhook_id,
            body_sha256=verified.body_sha256,
            event_type=event_type,
            classification=result.classification,
            details={
                "transaction_id": result.transaction_id,
                "fulfillment_release_ready": str(result.fulfillment_release_ready).lower(),
            },
        )
        return _response(200, {"accepted": True, "classification": result.classification})
    except (PeyPayloadError, PaymentMismatch) as exc:
        try:
            persist_webhook_receipt(
                client=dynamodb,
                table_name=table_name,
                partition_id=operation_id,
                webhook_id=verified.webhook_id,
                body_sha256=verified.body_sha256,
                event_type=event_type,
                classification="REVIEW_REQUIRED",
                details={
                    "transaction_id": transaction_id,
                    "qr_id": qr_id,
                    "reason": str(exc)[:300],
                },
            )
        except Exception:
            return _response(500, {"error": "review_receipt_persistence_failed"})
        return _response(200, {"accepted": True, "classification": "REVIEW_REQUIRED"})
    except Exception:
        # Payment and lifecycle transitions must be durably reconciled before ACK.
        # Pey/API/DynamoDB transient or unknown errors are not ACKed; provider retries.
        return _response(500, {"error": "webhook_processing_not_durably_completed"})






def _merchant_write_audit_writer(dynamodb: Any, table_name: str, merchant_id: str):
    def write(*, event_type: str, actor_id: str, payload: Mapping[str, Any]) -> None:
        record_id = str(uuid4())
        dynamodb.put_item(TableName=table_name, Item={
            "operation_id": {"S": "MERCHANT#" + merchant_id},
            "record_key": {"S": "WRITE_AUDIT#" + record_id},
            "event_type": {"S": event_type}, "actor_id": {"S": actor_id},
            "payload_json": {"S": json.dumps(dict(payload), sort_keys=True)},
            "occurred_at": {"S": datetime.now(timezone.utc).isoformat()},
            "epistemic_status": {"S": "OBSERVED"},
        }, ConditionExpression="attribute_not_exists(operation_id) AND attribute_not_exists(record_key)")
    return write


def _provider_scope_verifier(secrets_client: Any, merchant_id: str):
    def verify(provider: str, details: Mapping[str, Any]) -> Mapping[str, Any]:
        import urllib.request
        import urllib.error
        secret = secrets_client.get_secret_value(
            SecretId=f"mesa/merchants/{merchant_id}/store-connection"
        )
        connection = json.loads(secret.get("SecretString") or "{}")
        if not isinstance(connection, dict) or connection.get("provider") != provider:
            return {"credential_valid": False, "effective_scopes": [], "source_reference": "provider:identity-mismatch"}
        if provider == "shopify":
            shop = connection.get("shop_domain")
            token = connection.get("access_token")
            if not isinstance(shop, str) or not shop.endswith(".myshopify.com") or not isinstance(token, str) or not token:
                return {"credential_valid": False, "effective_scopes": [], "source_reference": "shopify:credentials-missing"}
            request = urllib.request.Request(
                f"https://{shop}/admin/oauth/access_scopes.json",
                headers={"X-Shopify-Access-Token": token, "Accept": "application/json"},
                method="GET",
            )
            with urllib.request.urlopen(request, timeout=10) as response:
                payload = json.loads(response.read(262145).decode("utf-8"))
            scopes = payload.get("access_scopes") if isinstance(payload, dict) else None
            if not isinstance(scopes, list):
                raise RuntimeError("Shopify did not return effective access scopes.")
            effective = [item.get("handle") for item in scopes if isinstance(item, dict) and isinstance(item.get("handle"), str)]
            return {"credential_valid": True, "effective_scopes": effective,
                    "source_reference": "shopify:access_scopes_readback"}
        if provider == "woocommerce":
            store_url = connection.get("store_url")
            consumer_key, consumer_secret = connection.get("consumer_key"), connection.get("consumer_secret")
            if not all(isinstance(v, str) and v for v in (store_url, consumer_key, consumer_secret)):
                return {"credential_valid": False, "effective_scopes": [], "source_reference": "woocommerce:credentials-missing"}
            import base64
            auth = base64.b64encode((consumer_key + ":" + consumer_secret).encode("utf-8")).decode("ascii")
            request = urllib.request.Request(
                store_url.rstrip("/") + "/wp-json/mesa/v1/credential-scope",
                headers={"Authorization": "Basic " + auth, "Accept": "application/json"},
                method="GET",
            )
            with urllib.request.urlopen(request, timeout=10) as response:
                payload = json.loads(response.read(65537).decode("utf-8"))
            effective = payload.get("effective_scopes") if isinstance(payload, dict) else None
            if not isinstance(effective, list) or not all(isinstance(v, str) for v in effective):
                raise RuntimeError("WooCommerce scope bridge did not return verified permissions.")
            return {"credential_valid": True, "effective_scopes": effective,
                    "source_reference": "woocommerce:api-key-permission-readback"}
        return {"credential_valid": False, "effective_scopes": [], "source_reference": "provider:unsupported"}
    return verify


def create_merchant_write_consent_endpoint(
    event: Mapping[str, Any], *, dynamodb: Any, secrets_client: Any, table_name: str,
) -> dict[str, Any]:
    try:
        actor = actor_from_apigateway_event(event)
    except AuthenticationError:
        return _response(401, {"error": "authenticated_merchant_owner_required"})
    params = event.get("pathParameters") or {}
    merchant_id = params.get("merchantId") if isinstance(params, dict) else None
    if not actor.has_role("merchant_owner") or merchant_id != actor.organization_id:
        return _response(403, {"error": "merchant_owner_identity_mismatch"})
    try:
        payload = json.loads(event.get("body") or "{}")
    except json.JSONDecodeError:
        return _response(400, {"error": "invalid_json_body"})
    if not isinstance(payload, dict):
        return _response(400, {"error": "request_body_must_be_object"})
    provider = payload.get("provider")
    scopes = payload.get("declared_scopes")
    consent_id = payload.get("consent_id")
    expires_text = payload.get("expires_at")
    if (provider not in {"shopify", "woocommerce"} or not isinstance(scopes, list)
            or not all(isinstance(v, str) for v in scopes)
            or not isinstance(consent_id, str) or not consent_id
            or not isinstance(expires_text, str)):
        return _response(400, {"error": "provider_consent_scopes_and_expiry_required"})
    try:
        expires_at = datetime.fromisoformat(expires_text.replace("Z", "+00:00"))
        connection_secret = secrets_client.get_secret_value(
            SecretId=f"mesa/merchants/{merchant_id}/store-connection"
        )
        connection = json.loads(connection_secret.get("SecretString") or "{}")
        if not isinstance(connection, dict) or connection.get("provider") != provider:
            return _response(409, {"error": "registered_store_connection_mismatch"})
        token_mode = connection.get("token_mode", "")
        authority = MerchantWriteAuthority(
            dynamodb=dynamodb, table_name=table_name,
            provider_scope_verifier=_provider_scope_verifier(secrets_client, merchant_id),
            append_event=_merchant_write_audit_writer(dynamodb, table_name, merchant_id),
        )
        result = authority.record_consent(
            merchant_id=merchant_id, owner_actor_id=actor.actor_id, provider=provider,
            consent_id=consent_id, confirmed=payload.get("confirmed") is True,
            credential_reference=f"secretsmanager:mesa/merchants/{merchant_id}/store-connection",
            declared_scopes=tuple(scopes), token_mode=token_mode, expires_at=expires_at,
        )
    except (ValueError, MerchantWriteAuthorityError) as exc:
        return _response(409, {"error": "merchant_write_consent_rejected", "detail": str(exc)})
    except Exception:
        return _response(503, {"error": "provider_scope_or_credential_verification_unavailable",
                               "write_execution": "NOT_AUTHORIZED"})
    return _response(201, result)


def revoke_merchant_write_consent_endpoint(
    event: Mapping[str, Any], *, dynamodb: Any, table_name: str,
) -> dict[str, Any]:
    try:
        actor = actor_from_apigateway_event(event)
    except AuthenticationError:
        return _response(401, {"error": "authenticated_merchant_owner_required"})
    params = event.get("pathParameters") or {}
    merchant_id = params.get("merchantId") if isinstance(params, dict) else None
    consent_id = params.get("consentId") if isinstance(params, dict) else None
    try:
        payload = json.loads(event.get("body") or "{}")
    except json.JSONDecodeError:
        return _response(400, {"error": "invalid_json_body"})
    provider = payload.get("provider") if isinstance(payload, dict) else None
    if (not actor.has_role("merchant_owner") or merchant_id != actor.organization_id
            or provider not in {"shopify", "woocommerce"} or not isinstance(consent_id, str) or not consent_id):
        return _response(403, {"error": "merchant_write_consent_revocation_identity_mismatch"})
    try:
        authority = MerchantWriteAuthority(
            dynamodb=dynamodb, table_name=table_name,
            provider_scope_verifier=lambda _provider, _details: {"credential_valid": False, "effective_scopes": []},
            append_event=_merchant_write_audit_writer(dynamodb, table_name, merchant_id),
        )
        authority.revoke_consent(merchant_id=merchant_id, owner_actor_id=actor.actor_id,
            provider=provider, consent_id=consent_id, revocation_id=str(uuid4()))
    except Exception:
        return _response(500, {"error": "merchant_write_consent_revocation_not_persisted"})
    return _response(200, {"merchant_id": merchant_id, "provider": provider,
                           "write_execution": "NOT_AUTHORIZED", "consent_status": "REVOKED"})


def execute_commerce_fulfillment_endpoint(
    event: Mapping[str, Any], *, dynamodb: Any, secrets_client: Any, table_name: str,
) -> dict[str, Any]:
    try:
        owner = actor_from_apigateway_event(event)
    except AuthenticationError:
        return _response(401, {"error": "authenticated_merchant_owner_required"})
    if not owner.has_role("merchant_owner") or not owner.organization_id:
        return _response(403, {"error": "merchant_owner_role_required"})
    params = event.get("pathParameters") or {}
    operation_id = params.get("operationId") if isinstance(params, dict) else None
    try:
        payload = json.loads(event.get("body") or "{}")
    except json.JSONDecodeError:
        return _response(400, {"error": "invalid_json_body"})
    authorization_id = payload.get("authorization_id") if isinstance(payload, dict) else None
    if not isinstance(operation_id, str) or not operation_id or not isinstance(authorization_id, str) or not authorization_id:
        return _response(400, {"error": "operation_and_authorization_ids_required"})
    try:
        state = dynamodb.get_item(TableName=table_name, Key={
            "operation_id": {"S": operation_id}, "record_key": {"S": "STATE"},
        }, ConsistentRead=True).get("Item")
        if (not state or state.get("merchant_id", {}).get("S") != owner.organization_id
                or state.get("merchant_owner_actor_id", {}).get("S") != owner.actor_id):
            return _response(403, {"error": "operation_not_owned_by_authenticated_merchant"})
        auth = load_active_payment_authorization(client=dynamodb, table_name=table_name,
            operation_id=operation_id, authorization_id=authorization_id)
        offer_id = auth.get("offer_id")
        offer = dynamodb.get_item(TableName=table_name, Key={
            "operation_id": {"S": operation_id}, "record_key": {"S": "OFFER#" + offer_id},
        }, ConsistentRead=True).get("Item")
        if not offer:
            return _response(409, {"error": "persisted_merchant_offer_missing"})
        merchant_id = owner.organization_id
        connection_record = dynamodb.get_item(TableName=table_name, Key={
            "operation_id": {"S": "CONNECTOR#" + owner.actor_id},
            "record_key": {"S": "CONNECTION#shopify#primary"},
        }, ConsistentRead=True).get("Item")
        provider = "shopify"
        if not connection_record:
            connection_record = dynamodb.get_item(TableName=table_name, Key={
                "operation_id": {"S": "CONNECTOR#" + owner.actor_id},
                "record_key": {"S": "CONNECTION#woocommerce#primary"},
            }, ConsistentRead=True).get("Item")
            provider = "woocommerce"
        if not connection_record or connection_record.get("connection_status", {}).get("S") != "CONNECTED":
            return _response(409, {"error": "merchant_store_connection_not_verified",
                                   "write_execution": "NOT_AUTHORIZED"})
        connection_secret = secrets_client.get_secret_value(
            SecretId=f"mesa/merchants/{merchant_id}/store-connection")
        connection = json.loads(connection_secret.get("SecretString") or "{}")
        if not isinstance(connection, dict) or connection.get("provider") != provider:
            return _response(409, {"error": "merchant_store_provider_mismatch",
                                   "write_execution": "NOT_AUTHORIZED"})
        authority = MerchantWriteAuthority(
            dynamodb=dynamodb, table_name=table_name,
            provider_scope_verifier=_provider_scope_verifier(secrets_client, merchant_id),
            append_event=_merchant_write_audit_writer(dynamodb, table_name, merchant_id),
        )
        def authority_loader(op_id: str, auth_id: str) -> Mapping[str, Any]:
            persisted = dynamodb.get_item(TableName=table_name, Key={
                "operation_id": {"S": op_id}, "record_key": {"S": "STATE"},
            }, ConsistentRead=True).get("Item") or {}
            buyer_auth = load_active_payment_authorization(client=dynamodb, table_name=table_name,
                operation_id=op_id, authorization_id=auth_id)
            write = authority.resolve(merchant_id=merchant_id, provider=provider)
            return {
                **write, "provider": provider,
                "operation_status": persisted.get("operation_status", {}).get("S"),
                "payment_status": persisted.get("payment_status", {}).get("S"),
                "authorization_active": buyer_auth.get("authorization_id") == auth_id,
                "store_connection_status": connection_record.get("connection_status", {}).get("S"),
                "merchant_id": persisted.get("merchant_id", {}).get("S"),
                "buyer_id": persisted.get("buyer_id", {}).get("S"),
            }
        commerce_executor = CommerceWriteExecutor(
            dynamodb=dynamodb, table_name=table_name, authority_loader=authority_loader,
            append_event=lambda **event: append_operation_event(
                dynamodb=dynamodb, table_name=table_name, **event),
        )
        if provider == "shopify":
            provider_adapter = ShopifyOrderAdapter(
                shop_domain=connection.get("shop_domain"), access_token=connection.get("access_token"))
        else:
            provider_adapter = WooCommerceOrderAdapter(
                store_url=connection.get("store_url"), consumer_key=connection.get("consumer_key"),
                consumer_secret=connection.get("consumer_secret"))
        executor_actor = Actor(
            actor_id="mesa-fulfillment:" + owner.actor_id, role="fulfillment_executor",
            verified_at=datetime.now(timezone.utc), contact_reference="authenticated-merchant-owner",
            identity_provider="internal:mesa", roles=frozenset({"fulfillment_executor"}),
        )
        result = FulfillmentExecutor(dynamodb=dynamodb, table_name=table_name).execute_commerce(
            operation_id=operation_id, authorization_id=authorization_id, actor=executor_actor,
            commerce_executor=commerce_executor, provider_adapter=provider_adapter,
            source_reference=offer.get("source_reference", {}).get("S", ""),
        )
    except Exception as exc:
        return _response(409, {"error": "commerce_fulfillment_blocked_or_unknown",
                               "detail": type(exc).__name__, "write_execution": "NOT_AUTHORIZED"})
    return _response(200, {"operation_id": operation_id, **result})


def commerce_webhook_endpoint(
    event: Mapping[str, Any], *, dynamodb: Any, secrets_client: Any, table_name: str,
    provider: str,
) -> dict[str, Any]:
    headers = event.get("headers") if isinstance(event.get("headers"), dict) else {}
    source = headers.get("X-Shopify-Shop-Domain") if provider == "shopify" else headers.get("X-WC-Webhook-Source")
    if not isinstance(source, str) or not source:
        return _response(400, {"error": "provider_store_identity_header_required"})
    from urllib.parse import urlsplit
    host = (urlsplit(source).hostname or source.split("/")[0]).lower()
    try:
        matches = []
        response = dynamodb.scan(TableName=table_name,
            FilterExpression="connector_type = :kind AND platform = :provider AND store_host = :host AND #status = :connected",
            ExpressionAttributeNames={"#status": "status"},
            ExpressionAttributeValues={":kind": {"S": "MERCHANT_STORE"}, ":provider": {"S": provider},
                ":host": {"S": host}, ":connected": {"S": "CONNECTED"}})
        matches.extend(response.get("Items", []))
        while response.get("LastEvaluatedKey"):
            response = dynamodb.scan(TableName=table_name,
                FilterExpression="connector_type = :kind AND platform = :provider AND store_host = :host AND #status = :connected",
                ExpressionAttributeNames={"#status": "status"},
                ExpressionAttributeValues={":kind": {"S": "MERCHANT_STORE"}, ":provider": {"S": provider},
                    ":host": {"S": host}, ":connected": {"S": "CONNECTED"}},
                ExclusiveStartKey=response["LastEvaluatedKey"])
            matches.extend(response.get("Items", []))
        if len(matches) != 1:
            return _response(409, {"error": "merchant_store_registration_ambiguous_or_missing"})
        merchant_id = matches[0].get("merchant_id", {}).get("S", "")
        secret_ref = matches[0].get("secret_reference", {}).get("S", "")
        secret_name = secret_ref.removeprefix("secretsmanager:")
        secret = json.loads(secrets_client.get_secret_value(SecretId=secret_name).get("SecretString") or "{}")
        webhook_secret = secret.get("webhook_secret")
        if not isinstance(webhook_secret, str) or not webhook_secret:
            return _response(503, {"error": "merchant_webhook_secret_not_configured"})
        def secret_loader(_merchant_id: str, _provider: str) -> str:
            if _merchant_id != merchant_id or _provider != provider:
                raise RuntimeError("Webhook merchant routing mismatch.")
            return webhook_secret
        def adapter_loader(_merchant_id: str, _provider: str):
            if provider == "shopify":
                return ShopifyOrderAdapter(shop_domain=secret["shop_domain"], access_token=secret["access_token"])
            return WooCommerceOrderAdapter(store_url=secret["store_url"],
                consumer_key=secret["consumer_key"], consumer_secret=secret["consumer_secret"])
        processor = CommerceWebhookProcessor(
            dynamodb=dynamodb, table_name=table_name, secret_loader=secret_loader,
            adapter_loader=adapter_loader,
            append_event=lambda **entry: append_operation_event(
                dynamodb=dynamodb, table_name=table_name, **entry),
        )
        return _response(200, processor.process(
            provider=provider, merchant_id=merchant_id,
            raw_body=api_gateway_raw_body(event), headers=headers,
        ))
    except CommerceWebhookError as exc:
        return _response(401, {"error": "commerce_webhook_rejected", "detail": str(exc)})
    except Exception:
        return _response(503, {"error": "commerce_webhook_processing_unavailable"})




def start_shopify_oauth_endpoint(
    event: Mapping[str, Any], *, dynamodb: Any, secrets_client: Any, table_name: str,
) -> dict[str, Any]:
    """Begin Shopify's offline OAuth flow for an authenticated merchant owner."""
    try:
        actor = actor_from_apigateway_event(event)
    except AuthenticationError:
        return _response(401, {"error": "authenticated_merchant_owner_required"})
    params = event.get("pathParameters") or {}
    merchant_id = params.get("merchantId") if isinstance(params, dict) else None
    if not actor.has_role("merchant_owner") or merchant_id != actor.organization_id:
        return _response(403, {"error": "merchant_owner_identity_mismatch"})
    try:
        payload = json.loads(event.get("body") or "{}")
    except json.JSONDecodeError:
        return _response(400, {"error": "invalid_json_body"})
    shop = payload.get("shop_domain") if isinstance(payload, dict) else None
    if not isinstance(shop, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}\.myshopify\.com", shop.lower()):
        return _response(400, {"error": "valid_shopify_myshopify_domain_required"})
    try:
        app_config = json.loads(_secret_value(secrets_client, os.environ["SHOPIFY_APP_CREDENTIALS_SECRET_ARN"]))
        client_id = app_config.get("client_id")
        redirect_uri = app_config.get("redirect_uri")
        if not all(isinstance(v, str) and v for v in (client_id, redirect_uri, app_config.get("client_secret"))):
            return _response(503, {"error": "shopify_app_credentials_incomplete"})
        state = uuid4().hex
        expires = datetime.now(timezone.utc) + __import__("datetime").timedelta(minutes=10)
        dynamodb.put_item(TableName=table_name, Item={
            "operation_id": {"S": "SHOPIFY_OAUTH#" + state},
            "record_key": {"S": "STATE"},
            "merchant_id": {"S": merchant_id}, "owner_actor_id": {"S": actor.actor_id},
            "shop_domain": {"S": shop.lower()}, "status": {"S": "PENDING"},
            "redirect_uri": {"S": redirect_uri},
            "expires_at": {"S": expires.isoformat()},
            "created_at": {"S": datetime.now(timezone.utc).isoformat()},
        }, ConditionExpression="attribute_not_exists(operation_id) AND attribute_not_exists(record_key)")
        from urllib.parse import urlencode
        query = urlencode({
            "client_id": client_id,
            "scope": "read_products,write_orders",
            "redirect_uri": redirect_uri,
            "state": state,
        })
        return {"statusCode": 302, "headers": {"Location": f"https://{shop.lower()}/admin/oauth/authorize?{query}",
                "Cache-Control": "no-store"}, "body": ""}
    except Exception:
        return _response(503, {"error": "shopify_oauth_install_not_started"})


def finish_shopify_oauth_endpoint(
    event: Mapping[str, Any], *, dynamodb: Any, secrets_client: Any, table_name: str,
) -> dict[str, Any]:
    """Validate Shopify OAuth HMAC/state, exchange the code, and persist an offline token."""
    import hmac
    import urllib.request
    from urllib.parse import urlencode
    query = event.get("queryStringParameters")
    if not isinstance(query, dict):
        return _response(400, {"error": "shopify_oauth_query_required"})
    shop, code, state, received_hmac = (query.get("shop"), query.get("code"),
        query.get("state"), query.get("hmac"))
    if not all(isinstance(v, str) and v for v in (shop, code, state, received_hmac)):
        return _response(400, {"error": "shopify_oauth_callback_fields_required"})
    shop = shop.lower()
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}\.myshopify\.com", shop):
        return _response(400, {"error": "shopify_shop_domain_invalid"})
    try:
        app_config = json.loads(_secret_value(secrets_client, os.environ["SHOPIFY_APP_CREDENTIALS_SECRET_ARN"]))
        app_secret = app_config.get("client_secret")
        client_id = app_config.get("client_id")
        if not isinstance(app_secret, str) or not app_secret or not isinstance(client_id, str) or not client_id:
            return _response(503, {"error": "shopify_app_credentials_incomplete"})
        message = "&".join(f"{key}={query[key]}" for key in sorted(query) if key not in {"hmac", "signature"})
        expected_hmac = hmac.new(app_secret.encode("utf-8"), message.encode("utf-8"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected_hmac, received_hmac):
            return _response(401, {"error": "shopify_oauth_hmac_invalid"})
        oauth_state = dynamodb.get_item(TableName=table_name, Key={
            "operation_id": {"S": "SHOPIFY_OAUTH#" + state}, "record_key": {"S": "STATE"},
        }, ConsistentRead=True).get("Item")
        if not oauth_state or oauth_state.get("status", {}).get("S") != "PENDING":
            return _response(409, {"error": "shopify_oauth_state_missing_or_consumed"})
        if oauth_state.get("shop_domain", {}).get("S") != shop:
            return _response(409, {"error": "shopify_oauth_shop_mismatch"})
        expires_at = datetime.fromisoformat(oauth_state.get("expires_at", {}).get("S", ""))
        if expires_at.tzinfo is None or datetime.now(timezone.utc) >= expires_at.astimezone(timezone.utc):
            return _response(409, {"error": "shopify_oauth_state_expired"})
        redirect_uri = oauth_state.get("redirect_uri", {}).get("S", "")
        token_request = urllib.request.Request(
            f"https://{shop}/admin/oauth/access_token",
            data=json.dumps({"client_id": client_id, "client_secret": app_secret, "code": code}).encode("utf-8"),
            headers={"Content-Type": "application/json", "Accept": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(token_request, timeout=15) as response:
            token_payload = json.loads(response.read(65537).decode("utf-8"))
        access_token = token_payload.get("access_token") if isinstance(token_payload, dict) else None
        if not isinstance(access_token, str) or not access_token:
            return _response(502, {"error": "shopify_offline_token_exchange_failed"})
        scope_request = urllib.request.Request(
            f"https://{shop}/admin/oauth/access_scopes.json",
            headers={"X-Shopify-Access-Token": access_token, "Accept": "application/json"},
            method="GET",
        )
        with urllib.request.urlopen(scope_request, timeout=10) as response:
            scope_payload = json.loads(response.read(262145).decode("utf-8"))
        scope_items = scope_payload.get("access_scopes") if isinstance(scope_payload, dict) else None
        if not isinstance(scope_items, list):
            return _response(502, {"error": "shopify_effective_scopes_unavailable"})
        effective_scopes = sorted({item.get("handle") for item in scope_items
                                    if isinstance(item, dict) and isinstance(item.get("handle"), str)})
        if "read_products" not in effective_scopes:
            return _response(409, {"error": "shopify_catalog_read_scope_missing"})
        merchant_id = oauth_state.get("merchant_id", {}).get("S", "")
        owner_id = oauth_state.get("owner_actor_id", {}).get("S", "")
        if not merchant_id or not owner_id:
            return _response(409, {"error": "shopify_oauth_owner_binding_missing"})
        connector_scopes = ["catalog.read"]
        if "write_orders" in effective_scopes:
            connector_scopes.append("orders.create")
        secret_name = f"mesa/merchants/{merchant_id}/store-connection"
        credentials = {
            "provider": "shopify", "shop_domain": shop, "access_token": access_token,
            "token_mode": "offline", "provider_scopes": effective_scopes,
            "webhook_secret": app_secret,
        }
        secret_text = json.dumps(credentials, separators=(",", ":"), ensure_ascii=False)
        try:
            secret_result = secrets_client.create_secret(
                Name=secret_name, SecretString=secret_text,
                Description="MESA Shopify offline OAuth connection; merchant-owner initiated.",
                Tags=[{"Key": "mesa-owner", "Value": merchant_id}, {"Key": "mesa-provider", "Value": "shopify"}],
            )
        except Exception as create_error:
            if "ResourceExistsException" not in type(create_error).__name__:
                raise
            secrets_client.put_secret_value(SecretId=secret_name, SecretString=secret_text)
            secret_result = secrets_client.describe_secret(SecretId=secret_name)
        secret_arn = secret_result.get("ARN")
        if not isinstance(secret_arn, str) or not secret_arn:
            raise RuntimeError("Shopify credential secret reference was not returned.")
        from mesa.connector_hub import ConnectorHub
        hub = ConnectorHub(client=dynamodb, table_name=table_name)
        existing = dynamodb.query(TableName=table_name,
            KeyConditionExpression="operation_id = :owner",
            ExpressionAttributeValues={":owner": {"S": "CONNECTOR#" + owner_id}},
            ConsistentRead=True).get("Items", [])
        store_record = next((item for item in existing
            if item.get("connector_type", {}).get("S") == "MERCHANT_STORE"
            and item.get("merchant_id", {}).get("S") == merchant_id
            and item.get("platform", {}).get("S") == "shopify"
            and item.get("store_host", {}).get("S") == shop), None)
        if store_record:
            dynamodb.update_item(TableName=table_name, Key={
                "operation_id": store_record["operation_id"], "record_key": store_record["record_key"],
            }, UpdateExpression="SET secret_reference = :secret, scopes_json = :scopes, #status = :connected, verified_at = :now",
                ExpressionAttributeNames={"#status": "status"},
                ExpressionAttributeValues={":secret": {"S": "secretsmanager:" + secret_name},
                    ":scopes": {"S": json.dumps(connector_scopes)},
                    ":connected": {"S": "CONNECTED"}, ":now": {"S": datetime.now(timezone.utc).isoformat()}})
        else:
            hub.register_store_connector(
                owner_actor_id=owner_id, merchant_id=merchant_id, actor_id=owner_id,
                store_url="https://" + shop, scopes=tuple(connector_scopes),
                human_consent_confirmed=True,
                secret_reference="secretsmanager:" + secret_name,
            )
            created = dynamodb.query(TableName=table_name,
                KeyConditionExpression="operation_id = :owner",
                ExpressionAttributeValues={":owner": {"S": "CONNECTOR#" + owner_id}},
                ConsistentRead=True).get("Items", [])
            for item in created:
                if item.get("merchant_id", {}).get("S") == merchant_id and item.get("platform", {}).get("S") == "shopify":
                    dynamodb.update_item(TableName=table_name,
                        Key={"operation_id": item["operation_id"], "record_key": item["record_key"]},
                        UpdateExpression="SET #status = :connected, verified_at = :now",
                        ExpressionAttributeNames={"#status": "status"},
                        ExpressionAttributeValues={":connected": {"S": "CONNECTED"},
                            ":now": {"S": datetime.now(timezone.utc).isoformat()}})
        dynamodb.put_item(TableName=table_name, Item={
            "operation_id": {"S": "CONNECTOR#" + owner_id},
            "record_key": {"S": "CONNECTION#shopify#primary"},
            "owner_actor_id": {"S": owner_id}, "merchant_id": {"S": merchant_id},
            "provider": {"S": "shopify"}, "connection_id": {"S": "primary"},
            "secret_reference": {"S": secret_arn}, "connection_status": {"S": "CONNECTED"},
            "created_at": {"S": datetime.now(timezone.utc).isoformat()},
            "human_consent_confirmed": {"BOOL": True},
            "token_mode": {"S": "offline"},
            "effective_scopes_json": {"S": json.dumps(effective_scopes)},
        })
        dynamodb.update_item(TableName=table_name, Key={
            "operation_id": {"S": "SHOPIFY_OAUTH#" + state}, "record_key": {"S": "STATE"},
        }, UpdateExpression="SET #status = :consumed, consumed_at = :now",
            ConditionExpression="#status = :pending",
            ExpressionAttributeNames={"#status": "status"},
            ExpressionAttributeValues={":consumed": {"S": "CONSUMED"},
                ":pending": {"S": "PENDING"}, ":now": {"S": datetime.now(timezone.utc).isoformat()}})
        _merchant_write_audit_writer(dynamodb, table_name, merchant_id)(
            event_type="SHOPIFY_OFFLINE_OAUTH_CONNECTED", actor_id=owner_id,
            payload={"merchant_id": merchant_id, "shop_domain": shop,
                     "effective_scopes": effective_scopes, "token_mode": "offline",
                     "credential_valid": True})
        return _response(200, {"provider": "shopify", "shop_domain": shop,
            "connection_status": "CONNECTED", "token_mode": "offline",
            "effective_scopes": effective_scopes,
            "write_execution": "NOT_AUTHORIZED",
            "merchant_write_consent_required": "write_orders" in effective_scopes})
    except Exception:
        return _response(502, {"error": "shopify_oauth_callback_not_durably_completed"})


def create_operation_endpoint(
    event: Mapping[str, Any],
    *,
    dynamodb: Any,
    table_name: str,
) -> dict[str, Any]:
    """Create a buyer-declared operation from an authenticated API Gateway request."""
    try:
        actor = actor_from_apigateway_event(event)
    except AuthenticationError:
        return _response(401, {"error": "authenticated_buyer_required"})
    if not actor.has_role("buyer"):
        return _response(403, {"error": "buyer_role_required"})

    body = event.get("body")
    if not isinstance(body, str) or not body:
        return _response(400, {"error": "request_body_required"})
    try:
        raw_body = base64.b64decode(body, validate=True) if event.get("isBase64Encoded") else body.encode("utf-8")
        payload = json.loads(raw_body)
    except (binascii.Error, UnicodeEncodeError, UnicodeDecodeError, json.JSONDecodeError):
        return _response(400, {"error": "invalid_json_body"})
    if not isinstance(payload, dict):
        return _response(400, {"error": "request_body_must_be_object"})

    try:
        result = create_buyer_operation(
            client=dynamodb,
            table_name=table_name,
            buyer_id=actor.actor_id,
            request=payload,
        )
    except OperationInputError as exc:
        return _response(400, {"error": "invalid_buyer_request", "detail": str(exc)})
    except OperationCreationConflict:
        return _response(409, {"error": "operation_creation_conflict"})
    except Exception:
        return _response(500, {"error": "operation_creation_not_durably_completed"})
    try:
        _advance_operation_state(
            dynamodb=dynamodb, table_name=table_name, operation_id=result["operation_id"],
            actor=actor, target_state="IN_RESEARCH",
        )
        result["status"] = "IN_RESEARCH"
        result["state_transition"] = "OBSERVED"
    except Exception:
        result["state_transition"] = "PENDING_RECONCILIATION"
    return _response(201, result)






def revoke_buyer_payment_authorization_endpoint(
    event: Mapping[str, Any],
    *,
    dynamodb: Any,
    table_name: str,
) -> dict[str, Any]:
    try:
        actor = actor_from_apigateway_event(event)
    except AuthenticationError:
        return _response(401, {"error": "authenticated_buyer_required"})
    if not actor.has_role("buyer"):
        return _response(403, {"error": "buyer_role_required"})
    params = event.get("pathParameters")
    operation_id = params.get("operationId") if isinstance(params, dict) else None
    authorization_id = params.get("authorizationId") if isinstance(params, dict) else None
    if not all(isinstance(value, str) and value for value in (operation_id, authorization_id)):
        return _response(400, {"error": "operation_and_authorization_ids_required"})
    body = event.get("body")
    try:
        payload = json.loads(body) if isinstance(body, str) and body else {}
    except json.JSONDecodeError:
        return _response(400, {"error": "invalid_json_body"})
    revocation_id = payload.get("revocation_id") if isinstance(payload, dict) else None
    if not isinstance(revocation_id, str) or not revocation_id.strip():
        return _response(400, {"error": "revocation_id_required"})
    now = datetime.now(timezone.utc)
    try:
        revoke_payment_authorization(
            client=dynamodb, table_name=table_name, operation_id=operation_id,
            buyer=actor, authorization_id=authorization_id,
            revocation_id=revocation_id, source_reference="cognito:sub",
            revoked_at=now,
        )
    except BuyerAuthorizationError as exc:
        return _response(409, {"error": "authorization_revocation_rejected", "detail": str(exc)})
    except Exception:
        return _response(500, {"error": "authorization_revocation_not_durably_completed"})
    return _response(201, {"authorization_id": authorization_id, "revocation_id": revocation_id,
                           "revoked_at": now.isoformat(), "epistemic_status": "DECLARED"})


def revoke_merchant_account_consent_endpoint(
    event: Mapping[str, Any],
    *,
    dynamodb: Any,
    table_name: str,
) -> dict[str, Any]:
    try:
        actor = actor_from_apigateway_event(event)
    except AuthenticationError:
        return _response(401, {"error": "authenticated_merchant_owner_required"})
    if not actor.has_role("merchant_owner"):
        return _response(403, {"error": "merchant_owner_role_required"})
    params = event.get("pathParameters")
    merchant_id = params.get("merchantId") if isinstance(params, dict) else None
    consent_id = params.get("consentId") if isinstance(params, dict) else None
    if merchant_id != actor.organization_id or not isinstance(consent_id, str) or not consent_id:
        return _response(403, {"error": "merchant_or_consent_identity_mismatch"})
    body = event.get("body")
    try:
        payload = json.loads(body) if isinstance(body, str) and body else {}
    except json.JSONDecodeError:
        return _response(400, {"error": "invalid_json_body"})
    revocation_id = payload.get("revocation_id") if isinstance(payload, dict) else None
    if not isinstance(revocation_id, str) or not revocation_id.strip():
        return _response(400, {"error": "revocation_id_required"})
    now = datetime.now(timezone.utc)
    try:
        revoke_merchant_payment_account(
            client=dynamodb, table_name=table_name, merchant_id=merchant_id,
            merchant_owner=actor, consent_id=consent_id,
            revocation_id=revocation_id, source_reference="cognito:sub",
            revoked_at=now,
        )
    except MerchantAccountAuthorizationError as exc:
        return _response(409, {"error": "merchant_consent_revocation_rejected", "detail": str(exc)})
    except Exception:
        return _response(500, {"error": "merchant_consent_revocation_not_durably_completed"})
    return _response(201, {"consent_id": consent_id, "revocation_id": revocation_id,
                           "revoked_at": now.isoformat(), "epistemic_status": "DECLARED"})


def create_merchant_account_consent_endpoint(
    event: Mapping[str, Any],
    *,
    dynamodb: Any,
    table_name: str,
) -> dict[str, Any]:
    """Persist a merchant owner's explicit authorization for a Pey destination account."""
    try:
        actor = actor_from_apigateway_event(event)
    except AuthenticationError:
        return _response(401, {"error": "authenticated_merchant_owner_required"})
    if not actor.has_role("merchant_owner"):
        return _response(403, {"error": "merchant_owner_role_required"})
    path_parameters = event.get("pathParameters")
    merchant_id = path_parameters.get("merchantId") if isinstance(path_parameters, dict) else None
    if merchant_id != actor.organization_id:
        return _response(403, {"error": "merchant_identity_binding_mismatch"})
    body = event.get("body")
    if not isinstance(body, str) or not body:
        return _response(400, {"error": "request_body_required"})
    try:
        raw_body = base64.b64decode(body, validate=True) if event.get("isBase64Encoded") else body.encode("utf-8")
        payload = json.loads(raw_body)
    except (binascii.Error, UnicodeEncodeError, UnicodeDecodeError, json.JSONDecodeError):
        return _response(400, {"error": "invalid_json_body"})
    if not isinstance(payload, dict):
        return _response(400, {"error": "request_body_must_be_object"})
    consent_id = payload.get("consent_id")
    bank_account_id = payload.get("bank_account_id")
    legal_name = payload.get("declared_legal_name")
    operation_id_scope = payload.get("operation_id")
    offer_id_scope = payload.get("offer_id")
    amount_scope = payload.get("amount")
    currency_scope = payload.get("currency")
    expires_text = payload.get("expires_at")
    if not all(isinstance(value, str) and value.strip() for value in (consent_id, bank_account_id, legal_name, operation_id_scope, offer_id_scope, amount_scope, currency_scope, expires_text)):
        return _response(400, {"error": "consent_and_exact_offer_scope_required"})
    try:
        expires_at = datetime.fromisoformat(expires_text)
        if expires_at.utcoffset() is None:
            raise ValueError("Consent expiry must include timezone.")
        offer_item = dynamodb.get_item(TableName=table_name, Key={
            "operation_id": {"S": operation_id_scope}, "record_key": {"S": "OFFER#" + offer_id_scope}
        }, ConsistentRead=True).get("Item")
        if (not offer_item or offer_item.get("offer_status", {}).get("S") != "CONFIRMED_BY_MERCHANT"
                or offer_item.get("merchant_id", {}).get("S") != merchant_id
                or offer_item.get("amount", {}).get("S") != str(amount_scope)
                or offer_item.get("currency", {}).get("S", "").upper() != currency_scope.upper()):
            return _response(409, {"error": "merchant_consent_scope_does_not_match_confirmed_offer"})
        offer_expiry = datetime.fromisoformat(offer_item["expires_at"]["S"])
        if not datetime.now(timezone.utc) < expires_at.astimezone(timezone.utc) <= offer_expiry.astimezone(timezone.utc):
            return _response(409, {"error": "merchant_consent_expiry_outside_offer_validity"})
    except (ValueError, KeyError):
        return _response(400, {"error": "merchant_consent_scope_invalid"})
    now = datetime.now(timezone.utc)
    try:
        authorize_merchant_payment_account(
            client=dynamodb,
            table_name=table_name,
            merchant_id=merchant_id,
            merchant_owner=actor,
            consent_id=consent_id,
            bank_account_id=bank_account_id,
            declared_legal_name=legal_name,
            source_reference="cognito:sub",
            authorized_at=now,
            now=now,
            operation_id_scope=operation_id_scope,
            offer_id_scope=offer_id_scope,
            authorized_amount=str(amount_scope),
            authorized_currency=currency_scope,
            expires_at=expires_at,
        )
    except MerchantAccountAuthorizationError as exc:
        return _response(400, {"error": "merchant_account_consent_rejected", "detail": str(exc)})
    except Exception:
        return _response(500, {"error": "merchant_account_consent_not_durably_completed"})
    return _response(201, {
        "consent_id": consent_id,
        "merchant_id": merchant_id,
        "bank_account_id": bank_account_id,
        "operation_id": operation_id_scope,
        "offer_id": offer_id_scope,
        "amount": str(amount_scope),
        "currency": currency_scope.upper(),
        "expires_at": expires_at.astimezone(timezone.utc).isoformat(),
        "authorized_at": now.isoformat(),
        "epistemic_status": "DECLARED",
    })


def create_authorized_qr_endpoint(
    event: Mapping[str, Any],
    *,
    dynamodb: Any,
    table_name: str,
    pey: PeyClient,
) -> dict[str, Any]:
    """Merchant-owner initiated QR creation using the persisted buyer authorization."""
    try:
        merchant_owner = actor_from_apigateway_event(event)
    except AuthenticationError:
        return _response(401, {"error": "authenticated_merchant_owner_required"})
    if not merchant_owner.has_role("merchant_owner"):
        return _response(403, {"error": "merchant_owner_role_required"})
    path_parameters = event.get("pathParameters")
    operation_id = path_parameters.get("operationId") if isinstance(path_parameters, dict) else None
    if not isinstance(operation_id, str) or not operation_id:
        return _response(400, {"error": "operation_id_required"})
    body = event.get("body")
    if not isinstance(body, str) or not body:
        return _response(400, {"error": "request_body_required"})
    try:
        raw_body = base64.b64decode(body, validate=True) if event.get("isBase64Encoded") else body.encode("utf-8")
        payload = json.loads(raw_body)
    except (binascii.Error, UnicodeEncodeError, UnicodeDecodeError, json.JSONDecodeError):
        return _response(400, {"error": "invalid_json_body"})
    if not isinstance(payload, dict):
        return _response(400, {"error": "request_body_must_be_object"})
    authorization_id = payload.get("authorization_id")
    consent_id = payload.get("merchant_account_consent_id")
    concept = payload.get("concept")
    num_ref = payload.get("num_ref")
    if not all(isinstance(value, str) and value.strip() for value in (authorization_id, consent_id, concept, num_ref)):
        return _response(400, {"error": "authorization_consent_concept_and_reference_required"})
    try:
        persisted = load_active_payment_authorization(
            client=dynamodb, table_name=table_name,
            operation_id=operation_id, authorization_id=authorization_id,
        )
        if persisted["merchant_id"] != merchant_owner.organization_id:
            return _response(403, {"error": "offer_belongs_to_different_merchant"})
        offer_item = dynamodb.get_item(
            TableName=table_name,
            Key={"operation_id": {"S": operation_id}, "record_key": {"S": f"OFFER#{persisted['offer_id']}"}},
            ConsistentRead=True,
        ).get("Item")
        if not offer_item or offer_item.get("offer_status", {}).get("S") != "CONFIRMED_BY_MERCHANT":
            return _response(404, {"error": "confirmed_offer_not_found"})
        buyer = Actor(
            actor_id=persisted["buyer_id"],
            role="buyer",
            verified_at=datetime.fromisoformat(persisted["buyer_verified_at"]),
            contact_reference=persisted["buyer_contact_reference"],
            identity_provider=persisted["buyer_identity_provider"] or None,
        )
        authorization = PaymentAuthorization(
            authorization_id=persisted["authorization_id"],
            operation_id=operation_id,
            offer_id=persisted["offer_id"],
            buyer_id=persisted["buyer_id"],
            merchant_id=persisted["merchant_id"],
            amount=Decimal(persisted["amount"]),
            currency=persisted["currency"],
            purpose=persisted["purpose"],
            authorized_at=datetime.fromisoformat(persisted["authorized_at"]),
            expires_at=datetime.fromisoformat(persisted["expires_at"]),
        )
        offer = Offer(
            offer_id=persisted["offer_id"],
            operation_id=operation_id,
            merchant_id=persisted["merchant_id"],
            amount=Decimal(persisted["amount"]),
            currency=persisted["currency"],
            description=offer_item["description"]["S"],
            source_reference=offer_item["source_reference"]["S"],
            observed_at=datetime.fromisoformat(offer_item["created_at"]["S"]),
            expires_at=datetime.fromisoformat(offer_item["expires_at"]["S"]),
        )
        qr = create_authorized_qr(
            dynamodb=dynamodb,
            table_name=table_name,
            pey=pey,
            actor=buyer,
            offer=offer,
            authorization=authorization,
            merchant_owner=merchant_owner,
            merchant_account_consent_id=consent_id,
            concept=concept,
            num_ref=num_ref,
            expiration_seconds=payload.get("expiration_seconds", 600),
        )
    except (BuyerAuthorizationError, QrCreationConflict, ValueError, KeyError) as exc:
        return _response(409, {"error": "authorized_qr_creation_rejected", "detail": str(exc)})
    except Exception:
        return _response(500, {"error": "qr_creation_outcome_requires_reconciliation"})
    now = datetime.now(timezone.utc)
    execution_actor = Actor(
        actor_id="mesa-api-execution", role="coordinator", verified_at=now,
        contact_reference="internal-service", identity_provider="internal:mesa",
        roles=frozenset({"coordinator"}),
    )
    try:
        _advance_operation_state(
            dynamodb=dynamodb, table_name=table_name, operation_id=operation_id,
            actor=execution_actor, target_state="IN_EXECUTION",
            evidence={"authorization_id": authorization_id},
        )
        state_transition = "OBSERVED"
    except Exception:
        state_transition = "PENDING_RECONCILIATION"
    return _response(201, {
        "operation_id": operation_id,
        "qr_id": qr.qr_id,
        "qr_string": qr.qr_string,
        "qr_image_base64": getattr(qr, "qr_image_base64", None),
        "amount": format(offer.amount, "f"),
        "currency": offer.currency,
        "payment_status": "PENDING",
        "epistemic_status": "OBSERVED",
        "state_transition": state_transition,
    })


def create_buyer_payment_authorization_endpoint(
    event: Mapping[str, Any],
    *,
    dynamodb: Any,
    table_name: str,
    pey: PeyClient | None = None,
) -> dict[str, Any]:
    """Persist buyer approval for the exact, currently confirmed merchant offer."""
    try:
        actor = actor_from_apigateway_event(event)
    except AuthenticationError:
        return _response(401, {"error": "authenticated_buyer_required"})
    if not actor.has_role("buyer"):
        return _response(403, {"error": "buyer_role_required"})
    path_parameters = event.get("pathParameters")
    operation_id = path_parameters.get("operationId") if isinstance(path_parameters, dict) else None
    offer_id = path_parameters.get("offerId") if isinstance(path_parameters, dict) else None
    if not all(isinstance(value, str) and value for value in (operation_id, offer_id)):
        return _response(400, {"error": "operation_and_offer_ids_required"})
    body = event.get("body")
    if not isinstance(body, str) or not body:
        return _response(400, {"error": "request_body_required"})
    try:
        raw_body = base64.b64decode(body, validate=True) if event.get("isBase64Encoded") else body.encode("utf-8")
        payload = json.loads(raw_body)
    except (binascii.Error, UnicodeEncodeError, UnicodeDecodeError, json.JSONDecodeError):
        return _response(400, {"error": "invalid_json_body"})
    if not isinstance(payload, dict):
        return _response(400, {"error": "request_body_must_be_object"})
    purpose = payload.get("purpose")
    expires_text = payload.get("expires_at")
    if not isinstance(purpose, str) or not purpose.strip() or not isinstance(expires_text, str):
        return _response(400, {"error": "purpose_and_expiry_required"})
    try:
        expires_at = datetime.fromisoformat(expires_text)
        now = datetime.now(timezone.utc)
        if expires_at.utcoffset() is None or not now < expires_at.astimezone(timezone.utc):
            raise ValueError("Authorization expiry must be in the future.")
        state = dynamodb.get_item(
            TableName=table_name,
            Key={"operation_id": {"S": operation_id}, "record_key": {"S": "STATE"}},
            ConsistentRead=True,
        ).get("Item")
        if not state or state.get("buyer_id", {}).get("S") != actor.actor_id:
            return _response(403, {"error": "operation_buyer_access_required"})
        offer = dynamodb.get_item(
            TableName=table_name,
            Key={"operation_id": {"S": operation_id}, "record_key": {"S": f"OFFER#{offer_id}"}},
            ConsistentRead=True,
        ).get("Item")
        if not offer or offer.get("offer_status", {}).get("S") != "CONFIRMED_BY_MERCHANT":
            return _response(404, {"error": "confirmed_offer_not_found"})
        offer_expiry = datetime.fromisoformat(offer["expires_at"]["S"])
        if offer_expiry.utcoffset() is None or not now < offer_expiry.astimezone(timezone.utc):
            return _response(409, {"error": "merchant_offer_expired"})
        if expires_at.astimezone(timezone.utc) > offer_expiry.astimezone(timezone.utc):
            return _response(400, {"error": "authorization_cannot_outlive_offer"})
        authorization = PaymentAuthorization(
            authorization_id=str(uuid5(NAMESPACE_URL, f"mesa:buyer-payment:{operation_id}:{offer_id}:{actor.actor_id}")),
            operation_id=operation_id,
            offer_id=offer_id,
            buyer_id=actor.actor_id,
            merchant_id=offer["merchant_id"]["S"],
            amount=Decimal(offer["amount"]["S"]),
            currency=offer["currency"]["S"],
            purpose=purpose.strip(),
            authorized_at=now,
            expires_at=expires_at.astimezone(timezone.utc),
        )
        existing_authorization = dynamodb.get_item(
            TableName=table_name,
            Key={"operation_id": {"S": operation_id},
                 "record_key": {"S": "AUTH#" + authorization.authorization_id}},
            ConsistentRead=True,
        ).get("Item")
        if existing_authorization:
            expected = {
                "buyer_id": actor.actor_id, "offer_id": offer_id,
                "merchant_id": authorization.merchant_id,
                "amount": format(authorization.amount, "f"),
                "currency": authorization.currency.upper(), "purpose": authorization.purpose,
                "expires_at": authorization.expires_at.isoformat(),
            }
            for field, value in expected.items():
                stored = existing_authorization.get(field, {}).get("S", "")
                if field == "expires_at":
                    stored = datetime.fromisoformat(stored).astimezone(timezone.utc).isoformat()
                    value = datetime.fromisoformat(value).astimezone(timezone.utc).isoformat()
                if stored != value:
                    return _response(409, {"error": "buyer_authorization_idempotency_conflict"})
            authorization = PaymentAuthorization(
                authorization_id=authorization.authorization_id, operation_id=operation_id,
                offer_id=offer_id, buyer_id=actor.actor_id, merchant_id=authorization.merchant_id,
                amount=authorization.amount, currency=authorization.currency, purpose=authorization.purpose,
                authorized_at=datetime.fromisoformat(existing_authorization["authorized_at"]["S"]),
                expires_at=datetime.fromisoformat(existing_authorization["expires_at"]["S"]),
            )
        else:
            persist_payment_authorization(
                client=dynamodb, table_name=table_name, buyer=actor,
                authorization=authorization, source_reference="cognito:sub", now=now,
            )
    except (ValueError, KeyError, InvalidOperation) as exc:
        return _response(400, {"error": "payment_authorization_rejected", "detail": str(exc)})
    except Exception:
        return _response(500, {"error": "payment_authorization_not_durably_completed"})
    qr_issuance: dict[str, Any] = {"status": "BLOCKED_PROVIDER_NOT_CONFIGURED" if pey is None else "BLOCKED_MERCHANT_CONSENT_NOT_FOUND"}
    if pey is not None:
        try:
            consent_partition = "MERCHANT#" + authorization.merchant_id
            candidates = dynamodb.query(
                TableName=table_name,
                KeyConditionExpression="operation_id = :partition AND begins_with(record_key, :prefix)",
                ExpressionAttributeValues={":partition": {"S": consent_partition}, ":prefix": {"S": "ACCOUNT_AUTH#"}},
                ConsistentRead=True,
            ).get("Items", [])
            selected = next((item for item in candidates if
                item.get("operation_id_scope", {}).get("S") == operation_id
                and item.get("offer_id_scope", {}).get("S") == offer_id
                and item.get("authorized_amount", {}).get("S") == format(authorization.amount, "f")
                and item.get("authorized_currency", {}).get("S", "").upper() == authorization.currency.upper()
                and item.get("expires_at", {}).get("S", "") > now.isoformat()
            ), None)
            if selected:
                consent_id = selected.get("consent_id", {}).get("S", "")
                owner_id = selected.get("owner_actor_id", {}).get("S", "")
                owner_verified = selected.get("owner_verified_at", {}).get("S", "")
                if consent_id and owner_id and owner_verified:
                    remaining = min(
                        (authorization.expires_at - now).total_seconds(),
                        (offer_expiry.astimezone(timezone.utc) - now).total_seconds(),
                        (datetime.fromisoformat(selected["expires_at"]["S"]).astimezone(timezone.utc) - now).total_seconds(),
                    )
                    qr_expiry = min(600, int(remaining))
                    if qr_expiry >= 360:
                        existing_intent = dynamodb.get_item(TableName=table_name, Key={
                            "operation_id": {"S": operation_id}, "record_key": {"S": "PAYMENT#INTENT"}
                        }, ConsistentRead=True).get("Item")
                        if existing_intent:
                            existing_auth_id = existing_intent.get("authorization_id", {}).get("S")
                            existing_status = existing_intent.get("intent_status", {}).get("S", "CREATION_UNKNOWN")
                            if existing_auth_id != authorization.authorization_id:
                                qr_issuance = {"status": "BLOCKED_EXISTING_PAYMENT_INTENT"}
                            elif existing_status == "QR_CREATED":
                                qr_issuance = {"status": "QR_CREATED", "qr_id": existing_intent.get("qr_id", {}).get("S", ""),
                                               "qr_string": existing_intent.get("qr_string", {}).get("S", ""),
                                               "qr_image_base64": existing_intent.get("qr_image_base64", {}).get("S"),
                                               "idempotent_replay": True}
                            else:
                                qr_issuance = {"status": existing_status, "idempotent_replay": True}
                            buyer = None
                        else:
                            buyer = actor
                        offer_contract = Offer(
                            offer_id=offer_id, operation_id=operation_id,
                            merchant_id=authorization.merchant_id, amount=authorization.amount,
                            currency=authorization.currency, description=offer["description"]["S"],
                            source_reference=offer["source_reference"]["S"],
                            observed_at=datetime.fromisoformat(offer["created_at"]["S"]),
                            expires_at=offer_expiry,
                        )
                        if buyer is not None:
                            qr = create_authorized_qr(
                                dynamodb=dynamodb, table_name=table_name, pey=pey,
                                actor=buyer, offer=offer_contract, authorization=authorization,
                                merchant_owner_actor_id=owner_id, merchant_account_consent_id=consent_id,
                                concept=purpose.strip()[:40],
                                num_ref=str(int(hashlib.sha256(authorization.authorization_id.encode()).hexdigest()[:12], 16) % 9999999 + 1).zfill(7),
                                expiration_seconds=qr_expiry, now=now,
                            )
                            qr_issuance = {"status": "QR_CREATED", "qr_id": qr.qr_id, "qr_string": qr.qr_string,
                                           "qr_image_base64": getattr(qr, "qr_image_base64", None)}
                    else:
                        qr_issuance = {"status": "BLOCKED_INSUFFICIENT_VALIDITY"}
                else:
                    qr_issuance = {"status": "BLOCKED_INCOMPLETE_MERCHANT_CONSENT"}
            else:
                qr_issuance = {"status": "BLOCKED_MERCHANT_CONSENT_NOT_FOUND"}
        except QrCreationConflict as exc:
            intent = dynamodb.get_item(TableName=table_name, Key={
                "operation_id": {"S": operation_id}, "record_key": {"S": "PAYMENT#INTENT"}
            }, ConsistentRead=True).get("Item") or {}
            intent_status = intent.get("intent_status", {}).get("S", "")
            qr_issuance = {"status": intent_status if intent_status in {"CREATION_UNKNOWN", "CREATION_FAILED", "CREATING"} else "BLOCKED_OR_RECONCILIATION_REQUIRED"}
        except Exception:
            qr_issuance = {"status": "OUTCOME_REQUIRES_RECONCILIATION"}
    try:
        _advance_operation_state(
            dynamodb=dynamodb, table_name=table_name, operation_id=operation_id,
            actor=actor, target_state="AUTHORIZED",
            evidence={"authorization_id": authorization.authorization_id},
        )
        state_transition = "OBSERVED"
        if qr_issuance.get("status") == "QR_CREATED":
            execution_actor = Actor(
                actor_id="mesa-api-execution", role="coordinator", verified_at=now,
                contact_reference="internal-service", identity_provider="internal:mesa",
                roles=frozenset({"coordinator"}),
            )
            _advance_operation_state(
                dynamodb=dynamodb, table_name=table_name, operation_id=operation_id,
                actor=execution_actor, target_state="IN_EXECUTION",
                evidence={"authorization_id": authorization.authorization_id},
            )
    except Exception:
        state_transition = "PENDING_RECONCILIATION"
    return _response(201, {
        "authorization_id": authorization.authorization_id,
        "operation_id": operation_id,
        "offer_id": offer_id,
        "merchant_id": authorization.merchant_id,
        "amount": format(authorization.amount, "f"),
        "currency": authorization.currency,
        "authorized_at": authorization.authorized_at.isoformat(),
        "expires_at": authorization.expires_at.isoformat(),
        "epistemic_status": "DECLARED",
        "state_transition": state_transition,
        "qr_issuance": qr_issuance,
    })


def create_merchant_offer_endpoint(
    event: Mapping[str, Any],
    *,
    dynamodb: Any,
    table_name: str,
) -> dict[str, Any]:
    """Record a merchant owner's explicit offer against a persisted catalog observation."""
    try:
        actor = actor_from_apigateway_event(event)
    except AuthenticationError:
        return _response(401, {"error": "authenticated_merchant_owner_required"})
    if not actor.has_role("merchant_owner"):
        return _response(403, {"error": "merchant_owner_role_required"})
    path_parameters = event.get("pathParameters")
    operation_id = path_parameters.get("operationId") if isinstance(path_parameters, dict) else None
    if not isinstance(operation_id, str) or not operation_id:
        return _response(400, {"error": "operation_id_required"})
    body = event.get("body")
    if not isinstance(body, str) or not body:
        return _response(400, {"error": "request_body_required"})
    try:
        raw_body = base64.b64decode(body, validate=True) if event.get("isBase64Encoded") else body.encode("utf-8")
        payload = json.loads(raw_body)
    except (binascii.Error, UnicodeEncodeError, UnicodeDecodeError, json.JSONDecodeError):
        return _response(400, {"error": "invalid_json_body"})
    if not isinstance(payload, dict):
        return _response(400, {"error": "request_body_must_be_object"})
    try:
        result = create_merchant_offer(
            client=dynamodb,
            table_name=table_name,
            merchant_owner=actor,
            operation_id=operation_id,
            request=payload,
        )
    except MerchantOfferError as exc:
        return _response(409, {"error": "merchant_offer_rejected", "detail": str(exc)})
    except Exception:
        return _response(500, {"error": "merchant_offer_not_durably_completed"})
    try:
        _advance_operation_state(
            dynamodb=dynamodb, table_name=table_name, operation_id=operation_id,
            actor=actor, target_state="OFFERED", evidence={"offer_id": result["offer_id"]},
        )
        result["state_transition"] = "OBSERVED"
    except Exception:
        result["state_transition"] = "PENDING_RECONCILIATION"
    return _response(201, result)


def create_catalog_assessment_endpoint(
    event: Mapping[str, Any], *, dynamodb: Any, secrets_client: Any, table_name: str,
) -> dict[str, Any]:
    """Refresh all registered, credentialed merchant catalogs for one operation."""
    try:
        actor = actor_from_apigateway_event(event)
    except AuthenticationError:
        return _response(401, {"error": "authenticated_participant_required"})
    params = event.get("pathParameters") or {}
    if not actor.has_role("merchant_owner") and not (actor.has_role("buyer") and isinstance(params, dict) and params.get("operationId")):
        return _response(403, {"error": "operation_participant_role_required"})
    operation_id = params.get("operationId") if isinstance(params, dict) else None
    if not isinstance(operation_id, str) or not operation_id:
        return _response(400, {"error": "operation_id_required"})
    try:
        state = dynamodb.get_item(TableName=table_name, Key={
            "operation_id": {"S": operation_id}, "record_key": {"S": "STATE"},
        }, ConsistentRead=True).get("Item")
        if not state:
            return _response(404, {"error": "operation_not_found"})
        buyer_id = state.get("buyer_id", {}).get("S")
        if actor.has_role("buyer") and actor.actor_id != buyer_id:
            return _response(403, {"error": "operation_participant_access_required"})
        if actor.has_role("merchant_owner") and (
            (state.get("merchant_id", {}).get("S") and actor.organization_id != state.get("merchant_id", {}).get("S"))
            or (state.get("merchant_owner_actor_id", {}).get("S") and actor.actor_id != state.get("merchant_owner_actor_id", {}).get("S"))
        ):
            return _response(403, {"error": "operation_participant_access_required"})
        passport = build_operation_passport(client=dynamodb, table_name=table_name, operation_id=operation_id)
        if passport.get("event_chain_status") != "VALID":
            return _response(409, {"error": "operation_evidence_chain_not_valid"})
        item_query = state.get("request_item_query", {}).get("S")
        quantity_text = state.get("request_quantity", {}).get("N")
        currency = state.get("request_currency", {}).get("S")
        if not all(isinstance(v, str) and v for v in (buyer_id, item_query, quantity_text, currency)):
            return _response(409, {"error": "persisted_buyer_request_incomplete"})

        connector_items = []
        if actor.has_role("merchant_owner"):
            connector_items = dynamodb.query(TableName=table_name,
                KeyConditionExpression="operation_id = :connector_partition",
                ExpressionAttributeValues={":connector_partition": {"S": "CONNECTOR#" + actor.actor_id}},
                ConsistentRead=True).get("Items", [])
        elif hasattr(dynamodb, "scan"):
            scan = dynamodb.scan(TableName=table_name,
                FilterExpression="connector_type = :kind AND #status = :connected",
                ExpressionAttributeNames={"#status": "status"},
                ExpressionAttributeValues={":kind": {"S": "MERCHANT_STORE"},
                    ":connected": {"S": "CONNECTED"}})
            connector_items.extend(scan.get("Items", []))
            while scan.get("LastEvaluatedKey"):
                scan = dynamodb.scan(TableName=table_name,
                    FilterExpression="connector_type = :kind AND #status = :connected",
                    ExpressionAttributeNames={"#status": "status"},
                    ExpressionAttributeValues={":kind": {"S": "MERCHANT_STORE"},
                        ":connected": {"S": "CONNECTED"}},
                    ExclusiveStartKey=scan["LastEvaluatedKey"])
                connector_items.extend(scan.get("Items", []))
        else:
            owner_id = actor.actor_id
            connector_items = dynamodb.query(TableName=table_name,
                KeyConditionExpression="operation_id = :connector_partition",
                ExpressionAttributeValues={":connector_partition": {"S": "CONNECTOR#" + owner_id}},
                ConsistentRead=True).get("Items", [])
        registered = []
        seen_merchants = set()
        from mesa.adapters.shopify import ShopifyAdminClient
        from mesa.adapters.woocommerce import WooCommerceClient
        from mesa.catalog_workflow import (
            BuyerRequest, run_catalog_assessment, run_multi_catalog_assessment,
        )
        for item in connector_items:
            if item.get("connector_type", {}).get("S") != "MERCHANT_STORE":
                continue
            merchant_id = item.get("merchant_id", {}).get("S", "")
            owner_id = item.get("owner_actor_id", {}).get("S", "")
            provider = item.get("platform", {}).get("S", "")
            if not merchant_id or merchant_id in seen_merchants or provider not in {"shopify", "woocommerce"}:
                continue
            allowed_statuses = {"PENDING_CREDENTIAL_VERIFICATION", "CONNECTED"} if actor.has_role("merchant_owner") else {"CONNECTED"}
            if item.get("status", {}).get("S") not in allowed_statuses:
                continue
            try:
                connector_scopes = json.loads(item.get("scopes_json", {}).get("S", "[]"))
            except (TypeError, ValueError):
                connector_scopes = []
            if "catalog.read" not in connector_scopes:
                continue
            secret_ref = item.get("secret_reference", {}).get("S", "").removeprefix("secretsmanager:")
            if not secret_ref:
                continue
            connection_text = secrets_client.get_secret_value(SecretId=secret_ref).get("SecretString")
            connection = json.loads(connection_text or "{}")
            if not isinstance(connection, dict) or connection.get("provider") != provider:
                continue
            if provider == "shopify":
                client = ShopifyAdminClient(shop_domain=connection.get("shop_domain"),
                                            access_token=connection.get("access_token"))
            else:
                client = WooCommerceClient(store_url=connection.get("store_url"),
                    consumer_key=connection.get("consumer_key"),
                    consumer_secret=connection.get("consumer_secret"))
            registered.append((merchant_id, client, item, owner_id))
            seen_merchants.add(merchant_id)
        if not registered:
            return _response(409, {"error": "merchant_store_registration_required" if actor.has_role("merchant_owner") else "no_registered_merchant_store_connectors"})
        request = BuyerRequest(operation_id=operation_id, buyer_id=buyer_id,
            item_query=item_query, quantity=int(quantity_text), currency=currency)
        if len(registered) == 1:
            merchant_id, client, connector, connector_owner = registered[0]
            result = run_catalog_assessment(
                request=request, merchant_id=merchant_id, provider_client=client,
                dynamodb=dynamodb, table_name=table_name, initiated_by=actor.actor_id)
            payload = {
                "operation_id": result.operation_id, "workflow_run_id": result.workflow_run_id,
                "status": result.status, "selected_source_reference": result.selected_source_reference,
                "evaluations": [asdict(v) for v in result.evaluations],
                "agent_executions": [asdict(v) for v in result.executions],
                "agent_handoffs": [asdict(v) for v in result.handoffs],
                "event_hashes": list(result.event_hashes), "epistemic_status": result.epistemic_status,
                "provider_count": 1, "freshness_status": "FRESH",
            }
        else:
            result = run_multi_catalog_assessment(
                request=request,
                registered_providers=tuple((merchant_id, client) for merchant_id, client, _, _ in registered),
                dynamodb=dynamodb, table_name=table_name, initiated_by=actor.actor_id,
                freshness_ttl_seconds=900)
            append_operation_event(dynamodb=dynamodb, table_name=table_name,
                operation_id=operation_id, event_type="MULTI_CATALOG_ASSESSMENT_COMPLETED",
                actor_id=actor.actor_id, payload={
                    "provider_count": len(result.provider_assessments), "status": result.status,
                    "observed_at": result.observed_at, "expires_at": result.expires_at,
                    "freshness_ttl_seconds": 900, "epistemic_status": result.epistemic_status,
                    "merchant_ids": [v.merchant_id for v in result.provider_assessments],
                })
            payload = {
                "operation_id": result.operation_id, "status": result.status,
                "provider_count": len(result.provider_assessments),
                "provider_assessments": [asdict(v) for v in result.provider_assessments],
                "evaluations": [asdict(v) for v in result.evaluations],
                "errors": list(result.errors), "observed_at": result.observed_at,
                "expires_at": result.expires_at, "freshness_status": "FRESH",
                "epistemic_status": result.epistemic_status,
            }
        for merchant_id, _, connector, connector_owner in registered:
            try:
                dynamodb.update_item(TableName=table_name, Key={
                    "operation_id": connector["operation_id"], "record_key": connector["record_key"],
                }, UpdateExpression="SET #status = :connected, verified_at = :now",
                    ExpressionAttributeNames={"#status": "status"},
                    ExpressionAttributeValues={":connected": {"S": "CONNECTED"},
                        ":now": {"S": datetime.now(timezone.utc).isoformat()}})
                dynamodb.update_item(TableName=table_name, Key={
                    "operation_id": {"S": "CONNECTOR#" + connector_owner},
                    "record_key": {"S": "CONNECTION#" + connector.get("platform", {}).get("S", "") + "#primary"},
                }, UpdateExpression="SET connection_status = :connected, verified_at = :now",
                    ExpressionAttributeValues={":connected": {"S": "CONNECTED"},
                        ":now": {"S": datetime.now(timezone.utc).isoformat()}})
            except Exception:
                pass
        payload.update({"merchant_confirmation_required": True, "offer_created": False,
                        "inventory_reserved": False, "payment_authorized": False})
        return _response(200, payload)
    except json.JSONDecodeError:
        return _response(503, {"error": "merchant_store_connection_secret_invalid_json"})
    except Exception as exc:
        return _response(502, {"error": "catalog_assessment_not_completed",
                               "failure_class": type(exc).__name__})

def discover_connector_endpoint(event: Mapping[str, Any]) -> dict[str, Any]:
    try:
        actor_from_apigateway_event(event)
    except AuthenticationError:
        return _response(401, {"error": "authenticated_participant_required"})
    body = event.get("body")
    try:
        payload = json.loads(body) if isinstance(body, str) and body else {}
    except json.JSONDecodeError:
        return _response(400, {"error": "invalid_json_body"})
    if not isinstance(payload, dict) or not isinstance(payload.get("url"), str):
        return _response(400, {"error": "connector_url_required"})
    try:
        candidate = discover_connector_url(payload["url"])
    except ConnectorError as exc:
        return _response(400, {"error": "connector_url_rejected", "detail": str(exc)})
    return _response(200, {
        "normalized_url": candidate.normalized_url,
        "host": candidate.host,
        "provider_hint": candidate.provider_hint,
        "required_setup": list(candidate.required_setup),
        "discovery_status": candidate.discovery_status,
        "connection_created": False,
        "credentials_accessed": False,
    })


def register_mcp_server_endpoint(
    event: Mapping[str, Any], *, dynamodb: Any, table_name: str,
) -> dict[str, Any]:
    try:
        actor = actor_from_apigateway_event(event)
    except AuthenticationError:
        return _response(401, {"error": "authenticated_participant_required"})
    body = event.get("body")
    try:
        payload = json.loads(body) if isinstance(body, str) and body else {}
    except json.JSONDecodeError:
        return _response(400, {"error": "invalid_json_body"})
    if not isinstance(payload, dict):
        return _response(400, {"error": "request_body_must_be_object"})
    scopes = payload.get("scopes")
    if not isinstance(scopes, list) or any(not isinstance(scope, str) for scope in scopes):
        return _response(400, {"error": "connector_scopes_required"})
    server_name = payload.get("server_name")
    server_url = payload.get("server_url")
    consent = payload.get("human_consent_confirmed")
    if not isinstance(server_name, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", server_name):
        return _response(400, {"error": "mcp_server_name_invalid"})
    secret_reference = f"secretsmanager:mesa/mcp/{actor.actor_id}/{server_name}"
    try:
        result = ConnectorHub(client=dynamodb, table_name=table_name).register_mcp_server(
            owner_id=actor.actor_id, actor_id=actor.actor_id,
            server_name=server_name, server_url=server_url, scopes=tuple(scopes),
            human_consent_confirmed=consent is True, secret_reference=secret_reference,
        )
    except ConnectorError as exc:
        return _response(409, {"error": "mcp_registration_rejected", "detail": str(exc)})
    except Exception:
        return _response(500, {"error": "mcp_registration_not_durably_completed"})
    return _response(201, {
        **result, "protocol_handshake": "NOT_PERFORMED",
        "tool_execution_authorized": False,
    })


def _mcp_operation_access(actor: Any, dynamodb: Any, table_name: str, operation_id: str) -> bool:
    state = dynamodb.get_item(TableName=table_name, Key={
        "operation_id": {"S": operation_id}, "record_key": {"S": "STATE"},
    }, ConsistentRead=True).get("Item")
    if not state:
        return False
    buyer_id = state.get("buyer_id", {}).get("S")
    merchant_id = state.get("merchant_id", {}).get("S")
    return actor.actor_id == buyer_id or (
        actor.has_role("merchant_owner") and actor.organization_id == merchant_id
    )


def mcp_handshake_endpoint(event: Mapping[str, Any], *, dynamodb: Any,
                           secrets_client: Any, table_name: str) -> dict[str, Any]:
    try:
        actor = actor_from_apigateway_event(event)
    except AuthenticationError:
        return _response(401, {"error": "authenticated_participant_required"})
    try:
        payload = json.loads(event.get("body") or "{}")
    except json.JSONDecodeError:
        return _response(400, {"error": "invalid_json_body"})
    if not isinstance(payload, dict) or not all(isinstance(payload.get(k), str) for k in ("connector_id", "operation_id")):
        return _response(400, {"error": "connector_and_operation_identity_required"})
    if not actor.has_role("merchant_owner"):
        return _response(403, {"error": "merchant_owner_must_initiate_mcp_handshake"})
    if not _mcp_operation_access(actor, dynamodb, table_name, payload["operation_id"]):
        return _response(404, {"error": "operation_not_found_for_participant"})
    operation_state = dynamodb.get_item(TableName=table_name, Key={
        "operation_id": {"S": payload["operation_id"]}, "record_key": {"S": "STATE"},
    }, ConsistentRead=True).get("Item") or {}
    offer_id = operation_state.get("offer_id", {}).get("S")
    offer = dynamodb.get_item(TableName=table_name, Key={
        "operation_id": {"S": payload["operation_id"]}, "record_key": {"S": f"OFFER#{offer_id}"},
    }, ConsistentRead=True).get("Item") if offer_id else None
    connector_owner_id = offer.get("merchant_owner_actor_id", {}).get("S") if offer else None
    if not connector_owner_id:
        return _response(409, {"error": "merchant_mcp_owner_not_resolved_from_confirmed_offer"})
    principal_type = "merchant" if actor.has_role("merchant_owner") else "user"
    principal_id = actor.organization_id if principal_type == "merchant" else actor.actor_id
    from mesa.connector_hub import ConnectorHub
    from mesa.mcp_runtime import MCPHttpTransport, MCPRuntime
    from mesa.passport_events import append_operation_event
    def server_loader(owner_id: str, connector_id: str) -> dict[str, Any]:
        record = dynamodb.get_item(TableName=table_name, Key={
            "operation_id": {"S": f"CONNECTOR#{owner_id}"},
            "record_key": {"S": f"MCP#{connector_id}"},
        }, ConsistentRead=True).get("Item")
        if not record or record.get("owner_id", {}).get("S") != owner_id:
            raise ValueError("MCP server not found for owner")
        secret_ref = record.get("secret_reference", {}).get("S", "")
        secret_id = secret_ref.split(":", 1)[1] if secret_ref.startswith("secretsmanager:") else ""
        credentials = json.loads(secrets_client.get_secret_value(SecretId=secret_id)["SecretString"])
        token = credentials.get("bearer_token") or credentials.get("access_token") or credentials.get("api_key")
        if not isinstance(token, str) or not token:
            raise ValueError("MCP bearer credential is unavailable")
        return {"status": record.get("status", {}).get("S"),
                "server_url": record.get("server_url", {}).get("S"), "bearer_token": token}
    def trace_writer(**trace: Any) -> None:
        operation = trace.get("operation_id")
        if not operation:
            return
        append_operation_event(
            dynamodb=dynamodb, table_name=table_name, operation_id=operation,
            event_type=str(trace["event_type"]), actor_id=str(trace.get("owner_id") or actor.actor_id),
            payload=sanitize_trace(trace),
        )
    try:
        runtime = MCPRuntime(hub=ConnectorHub(client=dynamodb, table_name=table_name),
            transport=MCPHttpTransport(timeout_seconds=12), server_loader=server_loader,
            trace_writer=trace_writer)
        result = runtime.handshake_and_discover(
            owner_id=actor.actor_id, connector_id=payload["connector_id"],
            operation_id=payload["operation_id"])
    except Exception:
        return _response(502, {"error": "mcp_handshake_or_discovery_failed"})
    return _response(200, result)


def mcp_tool_call_endpoint(event: Mapping[str, Any], *, dynamodb: Any,
                           secrets_client: Any, table_name: str) -> dict[str, Any]:
    try:
        actor = actor_from_apigateway_event(event)
    except AuthenticationError:
        return _response(401, {"error": "authenticated_participant_required"})
    try:
        payload = json.loads(event.get("body") or "{}")
    except json.JSONDecodeError:
        return _response(400, {"error": "invalid_json_body"})
    required = ("connector_id", "operation_id", "tool_name", "arguments")
    if not isinstance(payload, dict) or any(k not in payload for k in required):
        return _response(400, {"error": "mcp_tool_call_fields_required"})
    if not isinstance(payload["arguments"], dict):
        return _response(400, {"error": "mcp_tool_arguments_must_be_object"})
    if not _mcp_operation_access(actor, dynamodb, table_name, payload["operation_id"]):
        return _response(404, {"error": "operation_not_found_for_participant"})
    operation_state = dynamodb.get_item(TableName=table_name, Key={
        "operation_id": {"S": payload["operation_id"]}, "record_key": {"S": "STATE"},
    }, ConsistentRead=True).get("Item") or {}
    offer_id = operation_state.get("offer_id", {}).get("S")
    offer = dynamodb.get_item(TableName=table_name, Key={
        "operation_id": {"S": payload["operation_id"]}, "record_key": {"S": f"OFFER#{offer_id}"},
    }, ConsistentRead=True).get("Item") if offer_id else None
    connector_owner_id = offer.get("merchant_owner_actor_id", {}).get("S") if offer else None
    if not connector_owner_id:
        return _response(409, {"error": "merchant_mcp_owner_not_resolved_from_confirmed_offer"})
    principal_type = "merchant" if actor.has_role("merchant_owner") else "user"
    principal_id = actor.organization_id if principal_type == "merchant" else actor.actor_id
    from mesa.connector_hub import ConnectorHub
    from mesa.mcp_runtime import MCPHttpTransport, MCPRuntime
    from mesa.passport_events import append_operation_event
    def server_loader(owner_id: str, connector_id: str) -> dict[str, Any]:
        record = dynamodb.get_item(TableName=table_name, Key={
            "operation_id": {"S": f"CONNECTOR#{owner_id}"},
            "record_key": {"S": f"MCP#{connector_id}"},
        }, ConsistentRead=True).get("Item")
        if not record or record.get("owner_id", {}).get("S") != owner_id:
            raise ValueError("MCP server not found for owner")
        secret_ref = record.get("secret_reference", {}).get("S", "")
        secret_id = secret_ref.split(":", 1)[1] if secret_ref.startswith("secretsmanager:") else ""
        credentials = json.loads(secrets_client.get_secret_value(SecretId=secret_id)["SecretString"])
        token = credentials.get("bearer_token") or credentials.get("access_token") or credentials.get("api_key")
        if not isinstance(token, str) or not token:
            raise ValueError("MCP bearer credential is unavailable")
        return {"status": record.get("status", {}).get("S"),
                "server_url": record.get("server_url", {}).get("S"), "bearer_token": token}
    def trace_writer(**trace: Any) -> None:
        append_operation_event(
            dynamodb=dynamodb, table_name=table_name, operation_id=payload["operation_id"],
            event_type=str(trace["event_type"]), actor_id=actor.actor_id,
            payload=sanitize_trace(trace),
        )
    try:
        runtime = MCPRuntime(hub=ConnectorHub(client=dynamodb, table_name=table_name),
            transport=MCPHttpTransport(timeout_seconds=12), server_loader=server_loader,
            trace_writer=trace_writer)
        result = runtime.call_tool(
            owner_id=connector_owner_id, connector_id=payload["connector_id"],
            operation_id=payload["operation_id"], tool_name=payload["tool_name"],
            principal_type=principal_type, principal_id=principal_id,
            required_scopes=(), arguments=payload["arguments"])
    except Exception:
        return _response(409, {"error": "mcp_tool_call_rejected_or_unavailable"})
    return _response(200, result)


def verify_merchant_pey_connection_endpoint(
    event: Mapping[str, Any], *, dynamodb: Any, secrets_client: Any, table_name: str,
) -> dict[str, Any]:
    try:
        actor = actor_from_apigateway_event(event)
    except AuthenticationError:
        return _response(401, {"error": "authenticated_merchant_owner_required"})
    if not actor.has_role("merchant_owner") or not actor.organization_id:
        return _response(403, {"error": "merchant_owner_role_required"})
    try:
        payload = json.loads(event.get("body") or "{}")
    except json.JSONDecodeError:
        return _response(400, {"error": "invalid_json_body"})
    if not isinstance(payload, dict) or payload.get("provider") != "pey":
        return _response(400, {"error": "pey_connection_identity_required"})
    connection_id = payload.get("connection_id", "primary")
    if not isinstance(connection_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,48}", connection_id):
        return _response(400, {"error": "connection_id_invalid"})
    key = {"operation_id": {"S": f"CONNECTOR#{actor.actor_id}"},
           "record_key": {"S": f"CONNECTION#pey#{connection_id}"}}
    try:
        record = dynamodb.get_item(TableName=table_name, Key=key, ConsistentRead=True).get("Item")
        if not record or record.get("owner_actor_id", {}).get("S") != actor.actor_id:
            return _response(404, {"error": "pey_connection_not_found_for_owner"})
        if record.get("connection_status", {}).get("S") == "REVOKED":
            return _response(409, {"error": "pey_connection_revoked"})
        secret_reference = record.get("secret_reference", {}).get("S")
        secret = secrets_client.get_secret_value(SecretId=secret_reference)
        credentials = json.loads(secret.get("SecretString") or "{}")
        api_key = credentials.get("api_key") or credentials.get("access_token")
        bank_account_id = credentials.get("bank_account_id")
        legal_name = credentials.get("declared_legal_name")
        if not all(isinstance(value, str) and value.strip() for value in (api_key, bank_account_id, legal_name)):
            return _response(409, {"error": "pey_account_identity_fields_required"})
        account = PeyClient(api_key).get_bank_account(bank_account_id)
        normalize = lambda value: " ".join(value.casefold().split())
        if account.codi_status != "ACTIVE" or normalize(account.account_holder_name) != normalize(legal_name):
            return _response(409, {"error": "pey_account_identity_or_codi_status_mismatch", "provider_status": account.codi_status})
        dynamodb.update_item(
            TableName=table_name, Key=key,
            UpdateExpression="SET connection_status = :connected, verified_at = :now",
            ConditionExpression="owner_actor_id = :owner AND connection_status <> :revoked",
            ExpressionAttributeValues={":connected": {"S": "CONNECTED"}, ":now": {"S": datetime.now(timezone.utc).isoformat()}, ":owner": {"S": actor.actor_id}, ":revoked": {"S": "REVOKED"}},
        )
    except Exception:
        return _response(502, {"error": "pey_connection_verification_failed"})
    return _response(200, {
        "provider": "pey", "connection_id": connection_id,
        "connection_status": "CONNECTED", "bank_account_id": account.bank_account_id,
        "account_holder_name": account.account_holder_name,
        "codi_status": account.codi_status, "verification": "OBSERVED_FROM_PEY_READBACK",
    })


def revoke_connection_endpoint(event: Mapping[str, Any], *, dynamodb: Any, table_name: str) -> dict[str, Any]:
    try:
        actor = actor_from_apigateway_event(event)
    except AuthenticationError:
        return _response(401, {"error": "authenticated_merchant_owner_required"})
    if not actor.has_role("merchant_owner"):
        return _response(403, {"error": "merchant_owner_role_required"})
    try:
        payload = json.loads(event.get("body") or "{}")
    except json.JSONDecodeError:
        return _response(400, {"error": "invalid_json_body"})
    if not isinstance(payload, dict):
        return _response(400, {"error": "request_body_must_be_object"})
    provider, connection_id = payload.get("provider"), payload.get("connection_id")
    if provider not in {"shopify", "woocommerce", "pey", "mcp", "iot"} or not isinstance(connection_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,48}", connection_id):
        return _response(400, {"error": "connection_identity_invalid"})
    key = {"operation_id": {"S": f"CONNECTOR#{actor.actor_id}"},
           "record_key": {"S": f"CONNECTION#{provider}#{connection_id}"}}
    try:
        existing = dynamodb.get_item(TableName=table_name, Key=key, ConsistentRead=True).get("Item")
        if not existing or existing.get("owner_actor_id", {}).get("S") != actor.actor_id:
            return _response(404, {"error": "connection_not_found_for_owner"})
        dynamodb.update_item(
            TableName=table_name, Key=key,
            UpdateExpression="SET connection_status = :revoked, revoked_at = :now",
            ConditionExpression="owner_actor_id = :owner",
            ExpressionAttributeValues={":revoked": {"S": "REVOKED"}, ":now": {"S": datetime.now(timezone.utc).isoformat()}, ":owner": {"S": actor.actor_id}},
        )
        if provider in {"shopify", "woocommerce"}:
            registered = dynamodb.query(
                TableName=table_name,
                KeyConditionExpression="operation_id = :partition",
                ExpressionAttributeValues={":partition": {"S": f"CONNECTOR#{actor.actor_id}"}},
                ConsistentRead=True,
            ).get("Items", [])
            for item in registered:
                if item.get("record_key", {}).get("S", "").startswith("STORE#") and item.get("platform", {}).get("S") == provider:
                    dynamodb.update_item(
                        TableName=table_name,
                        Key={"operation_id": item["operation_id"], "record_key": item["record_key"]},
                        UpdateExpression="SET #status = :revoked",
                        ExpressionAttributeNames={"#status": "status"},
                        ExpressionAttributeValues={":revoked": {"S": "REVOKED"}},
                    )
    except Exception:
        return _response(500, {"error": "connection_revocation_not_durably_recorded"})
    return _response(200, {"provider": provider, "connection_id": connection_id, "connection_status": "REVOKED"})


def list_connections_endpoint(event: Mapping[str, Any], *, dynamodb: Any, table_name: str) -> dict[str, Any]:
    try:
        actor = actor_from_apigateway_event(event)
    except AuthenticationError:
        return _response(401, {"error": "authenticated_merchant_owner_required"})
    if not actor.has_role("merchant_owner"):
        return _response(403, {"error": "merchant_owner_role_required"})
    try:
        result = dynamodb.query(
            TableName=table_name,
            KeyConditionExpression="operation_id = :partition",
            ExpressionAttributeValues={":partition": {"S": f"CONNECTOR#{actor.actor_id}"}},
            ConsistentRead=True,
        )
        connections = []
        for item in result.get("Items", []):
            key = item.get("record_key", {}).get("S", "")
            if not key.startswith("CONNECTION#"):
                continue
            connections.append({
                "provider": item.get("provider", {}).get("S", "NOT_REPORTED"),
                "connection_id": item.get("connection_id", {}).get("S", "NOT_REPORTED"),
                "connection_status": item.get("connection_status", {}).get("S", "NOT_REPORTED"),
                "secret_reference": item.get("secret_reference", {}).get("S", ""),
                "created_at": item.get("created_at", {}).get("S", ""),
            })
    except Exception:
        return _response(500, {"error": "connection_status_not_available"})
    return _response(200, {"connections": connections})


def save_connection_credentials_endpoint(
    event: Mapping[str, Any], *, dynamodb: Any, secrets_client: Any, table_name: str,
) -> dict[str, Any]:
    """Store participant-supplied integration credentials in Secrets Manager only."""
    try:
        actor = actor_from_apigateway_event(event)
    except AuthenticationError:
        return _response(401, {"error": "authenticated_merchant_owner_required"})
    if not actor.has_role("merchant_owner") or not actor.organization_id:
        return _response(403, {"error": "verified_merchant_owner_required"})
    body = event.get("body")
    try:
        payload = json.loads(body) if isinstance(body, str) and body else {}
    except json.JSONDecodeError:
        return _response(400, {"error": "invalid_json_body"})
    if not isinstance(payload, dict):
        return _response(400, {"error": "request_body_must_be_object"})
    provider = payload.get("provider")
    connection_id = payload.get("connection_id", "primary")
    credentials = payload.get("credentials")
    if provider not in {"shopify", "woocommerce", "pey", "mcp", "iot"}:
        return _response(400, {"error": "unsupported_connection_provider"})
    if not isinstance(connection_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,48}", connection_id):
        return _response(400, {"error": "connection_id_invalid"})
    if provider in {"shopify", "woocommerce", "pey"} and connection_id != "primary":
        return _response(400, {"error": "this_provider_requires_primary_connection_id"})
    if not isinstance(credentials, dict) or not credentials:
        return _response(400, {"error": "credentials_object_required"})
    if any(not isinstance(k, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", k) or not isinstance(v, str) or not v.strip() for k, v in credentials.items()):
        return _response(400, {"error": "credential_fields_must_be_nonempty_strings"})
    if payload.get("human_consent_confirmed") is not True:
        return _response(400, {"error": "explicit_human_consent_required"})
    store_url = payload.get("store_url")
    discovered = None
    stored_credentials = dict(credentials)
    if provider in {"shopify", "woocommerce"}:
        if not isinstance(store_url, str) or not store_url.startswith("https://"):
            return _response(400, {"error": "https_store_url_required"})
        try:
            discovered = discover_connector_url(store_url)
        except ConnectorError as exc:
            return _response(400, {"error": "store_url_rejected", "detail": str(exc)})
        if discovered.provider_hint != provider:
            return _response(400, {"error": "store_provider_mismatch"})
        if provider == "shopify":
            access_token = credentials.get("access_token") or credentials.get("api_key")
            if not isinstance(access_token, str) or not access_token.strip():
                return _response(400, {"error": "shopify_access_token_required"})
            stored_credentials = {"provider": "shopify", "shop_domain": discovered.host, "access_token": access_token}
            token_mode = credentials.get("token_mode") or payload.get("token_mode")
            webhook_secret = credentials.get("webhook_secret") or payload.get("webhook_secret")
            if isinstance(token_mode, str) and token_mode:
                stored_credentials["token_mode"] = token_mode
            if isinstance(webhook_secret, str) and webhook_secret:
                stored_credentials["webhook_secret"] = webhook_secret
        else:
            consumer_key = credentials.get("consumer_key") or credentials.get("api_key")
            consumer_secret = credentials.get("consumer_secret") or credentials.get("api_secret")
            if not consumer_key or not consumer_secret:
                return _response(400, {"error": "woocommerce_consumer_key_and_secret_required"})
            stored_credentials = {"provider": "woocommerce", "store_url": discovered.normalized_url,
                                  "consumer_key": consumer_key, "consumer_secret": consumer_secret}
            webhook_secret = credentials.get("webhook_secret") or payload.get("webhook_secret")
            if isinstance(webhook_secret, str) and webhook_secret:
                stored_credentials["webhook_secret"] = webhook_secret
    scopes = payload.get("scopes", ["catalog.read"] if provider in {"shopify", "woocommerce"} else ["catalog.read"])
    if provider in {"shopify", "woocommerce", "mcp"}:
        from mesa.connector_hub import ALLOWED_SCOPES
        if not isinstance(scopes, list) or not scopes or any(not isinstance(scope, str) for scope in scopes) or not set(scopes).issubset(ALLOWED_SCOPES):
            return _response(400, {"error": "connector_scopes_invalid"})
    if provider == "iot":
        endpoint = payload.get("webhook_url")
        if not isinstance(endpoint, str):
            return _response(400, {"error": "iot_webhook_url_required"})
        try:
            from mesa.connector_hub import validate_public_https_url
            validate_public_https_url(endpoint)
        except ConnectorError as exc:
            return _response(400, {"error": "iot_webhook_url_rejected", "detail": str(exc)})
        bearer = credentials.get("bearer_token") or credentials.get("api_key")
        device_secret = credentials.get("device_secret") or credentials.get("api_secret")
        if not isinstance(bearer, str) or not isinstance(device_secret, str) or len(device_secret) < 16:
            return _response(400, {"error": "iot_bearer_and_device_signing_secrets_required"})
        stored_credentials = {"provider": "iot", "endpoint_url": endpoint,
                              "bearer_token": bearer, "device_secret": device_secret}
    if provider == "mcp":
        if not isinstance(payload.get("server_url"), str):
            return _response(400, {"error": "mcp_server_url_required"})
        try:
            from mesa.connector_hub import validate_public_https_url
            validate_public_https_url(payload["server_url"])
        except ConnectorError as exc:
            return _response(400, {"error": "mcp_server_url_rejected", "detail": str(exc)})
    secret_text = json.dumps(stored_credentials, separators=(",", ":"), ensure_ascii=False)
    if len(secret_text.encode("utf-8")) > 64000:
        return _response(413, {"error": "credentials_payload_too_large"})
    secret_name = (f"mesa/merchants/{actor.organization_id}/store-connection"
                   if provider in {"shopify", "woocommerce"}
                   else f"mesa/merchants/{actor.organization_id}/{provider}/{connection_id}")
    try:
        try:
            secret = secrets_client.create_secret(
                Name=secret_name, SecretString=secret_text,
                Description="MESA participant connection credential; owner-scoped.",
                Tags=[{"Key": "mesa-owner", "Value": actor.organization_id}, {"Key": "mesa-provider", "Value": provider}],
            )
        except Exception as create_error:
            if "ResourceExistsException" not in type(create_error).__name__:
                raise
            secrets_client.put_secret_value(SecretId=secret_name, SecretString=secret_text)
            secret = secrets_client.describe_secret(SecretId=secret_name)
        secret_arn = secret.get("ARN")
        if not isinstance(secret_arn, str) or not secret_arn:
            raise RuntimeError("Secrets Manager did not return a secure reference.")
        secret_reference = f"secretsmanager:{secret_name}"
        if provider in {"shopify", "woocommerce"}:
            ConnectorHub(client=dynamodb, table_name=table_name).register_store_connector(
                owner_actor_id=actor.actor_id, merchant_id=actor.organization_id,
                actor_id=actor.actor_id, store_url=discovered.normalized_url,
                scopes=tuple(scopes), human_consent_confirmed=True,
                secret_reference=secret_reference,
            )
        elif provider == "mcp":
            ConnectorHub(client=dynamodb, table_name=table_name).register_mcp_server(
                owner_id=actor.actor_id, actor_id=actor.actor_id,
                server_name=connection_id, server_url=payload["server_url"],
                scopes=tuple(scopes), human_consent_confirmed=True,
                secret_reference=secret_reference,
            )
        now = datetime.now(timezone.utc).isoformat()
        dynamodb.put_item(
            TableName=table_name,
            Item={
                "operation_id": {"S": f"CONNECTOR#{actor.actor_id}"},
                "record_key": {"S": f"CONNECTION#{provider}#{connection_id}"},
                "owner_actor_id": {"S": actor.actor_id},
                "merchant_id": {"S": actor.organization_id},
                "provider": {"S": provider},
                "connection_id": {"S": connection_id},
                "secret_reference": {"S": secret_arn},
                "connection_status": {"S": "PENDING_CREDENTIAL_VERIFICATION" if provider in {"shopify", "woocommerce"} else "PENDING_VERIFICATION"},
                "created_at": {"S": now},
                "human_consent_confirmed": {"BOOL": True},
            },
        )
    except Exception:
        return _response(500, {"error": "connection_credentials_not_durably_saved"})
    return _response(201, {
        "provider": provider, "connection_id": connection_id,
        "connection_status": "PENDING_VERIFICATION",
        "secret_reference": secret_arn,
        "secret_returned": False,
        "verification_performed": False,
    })


def register_store_connector_endpoint(
    event: Mapping[str, Any], *, dynamodb: Any, table_name: str,
) -> dict[str, Any]:
    """Register a Shopify/WooCommerce store without granting write execution."""
    try:
        actor = actor_from_apigateway_event(event)
    except AuthenticationError:
        return _response(401, {"error": "authenticated_merchant_owner_required"})
    if not actor.has_role("merchant_owner") or not actor.organization_id:
        return _response(403, {"error": "verified_merchant_owner_and_organization_required"})
    body = event.get("body")
    try:
        payload = json.loads(body) if isinstance(body, str) and body else {}
    except json.JSONDecodeError:
        return _response(400, {"error": "invalid_json_body"})
    if not isinstance(payload, dict):
        return _response(400, {"error": "request_body_must_be_object"})
    scopes = payload.get("scopes")
    if not isinstance(scopes, list) or any(not isinstance(scope, str) for scope in scopes):
        return _response(400, {"error": "connector_scopes_required"})
    store_url = payload.get("store_url")
    if not isinstance(store_url, str):
        return _response(400, {"error": "store_url_required"})
    secret_reference = f"secretsmanager:mesa/merchants/{actor.organization_id}/store-connection"
    try:
        result = ConnectorHub(client=dynamodb, table_name=table_name).register_store_connector(
            owner_actor_id=actor.actor_id, merchant_id=actor.organization_id,
            actor_id=actor.actor_id, store_url=store_url, scopes=tuple(scopes),
            human_consent_confirmed=payload.get("human_consent_confirmed") is True,
            secret_reference=secret_reference,
        )
    except ConnectorError as exc:
        return _response(409, {"error": "store_connector_registration_rejected", "detail": str(exc)})
    except Exception:
        return _response(500, {"error": "store_connector_not_durably_registered"})
    return _response(201, result)


def confirm_operation_fulfillment_endpoint(
    event: Mapping[str, Any], *, dynamodb: Any, table_name: str,
) -> dict[str, Any]:
    try:
        buyer = actor_from_apigateway_event(event)
    except AuthenticationError:
        return _response(401, {"error": "authenticated_buyer_required"})
    if not buyer.has_role("buyer"):
        return _response(403, {"error": "buyer_role_required"})
    params = event.get("pathParameters")
    operation_id = params.get("operationId") if isinstance(params, dict) else None
    fulfillment_id = params.get("fulfillmentId") if isinstance(params, dict) else None
    if not all(isinstance(value, str) and value for value in (operation_id, fulfillment_id)):
        return _response(400, {"error": "operation_and_fulfillment_ids_required"})
    body = event.get("body")
    try:
        payload = json.loads(body) if isinstance(body, str) and body else {}
    except json.JSONDecodeError:
        return _response(400, {"error": "invalid_json_body"})
    evidence_reference = payload.get("evidence_reference") if isinstance(payload, dict) else None
    if not isinstance(evidence_reference, str) or not evidence_reference.strip():
        return _response(400, {"error": "buyer_evidence_reference_required"})
    service = FulfillmentExecutor(dynamodb=dynamodb, table_name=table_name)
    try:
        confirmation = service.confirm_buyer_delivery(
            operation_id=operation_id, fulfillment_id=fulfillment_id,
            buyer=buyer, evidence_reference=evidence_reference,
        )
        now = datetime.now(timezone.utc)
        executor = Actor(
            actor_id="mesa-fulfillment-completion", role="fulfillment_executor",
            verified_at=now, contact_reference="buyer-confirmed-evidence",
            identity_provider="internal:mesa", roles=frozenset({"fulfillment_executor"}),
        )
        completed = service.complete_operation(
            operation_id=operation_id, fulfillment_id=fulfillment_id, actor=executor,
        )
    except FulfillmentError as exc:
        return _response(409, {"error": "fulfillment_confirmation_rejected", "detail": str(exc)})
    except Exception:
        return _response(500, {"error": "fulfillment_completion_not_durably_recorded"})
    return _response(200, {**confirmation, **completed})


def store_operation_evidence_endpoint(
    event: Mapping[str, Any], *, dynamodb: Any, object_store: Any,
    table_name: str, bucket_name: str,
) -> dict[str, Any]:
    try:
        actor = actor_from_apigateway_event(event)
    except AuthenticationError:
        return _response(401, {"error": "authenticated_participant_required"})
    params = event.get("pathParameters")
    operation_id = params.get("operationId") if isinstance(params, dict) else None
    if not isinstance(operation_id, str) or not operation_id:
        return _response(400, {"error": "operation_id_required"})
    body = event.get("body")
    try:
        raw = base64.b64decode(body, validate=True) if event.get("isBase64Encoded") else body.encode("utf-8")
        payload = json.loads(raw)
    except (TypeError, binascii.Error, UnicodeEncodeError, UnicodeDecodeError, json.JSONDecodeError):
        return _response(400, {"error": "invalid_json_body"})
    if not isinstance(payload, dict):
        return _response(400, {"error": "request_body_must_be_object"})
    encoded = payload.get("content_base64")
    if not isinstance(encoded, str):
        return _response(400, {"error": "content_base64_required"})
    try:
        content = base64.b64decode(encoded, validate=True)
        result = EvidenceVault(
            dynamodb=dynamodb, object_store=object_store, table_name=table_name,
            bucket_name=bucket_name,
        ).store(
            operation_id=operation_id, actor=actor, content=content,
            media_type=payload.get("media_type", ""),
            file_name=payload.get("file_name", ""),
            source_reference=payload.get("source_reference", ""),
        )
    except (binascii.Error, EvidenceVaultError, ValueError) as exc:
        return _response(409, {"error": "evidence_store_rejected", "detail": str(exc)})
    except Exception:
        return _response(500, {"error": "evidence_store_not_durably_completed"})
    return _response(201, {"operation_id": operation_id, **result})


def get_operation_evidence_endpoint(
    event: Mapping[str, Any], *, dynamodb: Any, object_store: Any,
    table_name: str, bucket_name: str,
) -> dict[str, Any]:
    try:
        actor = actor_from_apigateway_event(event)
    except AuthenticationError:
        return _response(401, {"error": "authenticated_participant_required"})
    params = event.get("pathParameters")
    operation_id = params.get("operationId") if isinstance(params, dict) else None
    evidence_id = params.get("evidenceId") if isinstance(params, dict) else None
    if not all(isinstance(value, str) and value for value in (operation_id, evidence_id)):
        return _response(400, {"error": "operation_and_evidence_ids_required"})
    try:
        content = EvidenceVault(
            dynamodb=dynamodb, object_store=object_store, table_name=table_name,
            bucket_name=bucket_name,
        ).retrieve(operation_id=operation_id, evidence_id=evidence_id, actor=actor)
        digest = __import__("hashlib").sha256(content).hexdigest()
    except EvidenceVaultError as exc:
        return _response(403, {"error": "evidence_retrieval_rejected", "detail": str(exc)})
    except Exception:
        return _response(500, {"error": "evidence_retrieval_failed"})
    return _response(200, {
        "operation_id": operation_id, "evidence_id": evidence_id,
        "content_base64": base64.b64encode(content).decode("ascii"),
        "sha256": digest, "integrity_status": "VERIFIED",
    })


def run_operation_agents_endpoint(
    event: Mapping[str, Any],
    *,
    dynamodb: Any,
    secrets_client: Any,
    table_name: str,
    model_gateway_secret_arn: str,
) -> dict[str, Any]:
    """Run registered agents against an authorized operation and persist full provenance."""
    try:
        actor = actor_from_apigateway_event(event)
    except AuthenticationError:
        return _response(401, {"error": "authenticated_participant_required"})
    if not (actor.has_role("buyer") or actor.has_role("merchant_owner")):
        return _response(403, {"error": "operation_participant_role_required"})
    params = event.get("pathParameters")
    operation_id = params.get("operationId") if isinstance(params, dict) else None
    if not isinstance(operation_id, str) or not operation_id:
        return _response(400, {"error": "operation_id_required"})
    try:
        state = dynamodb.get_item(
            TableName=table_name,
            Key={"operation_id": {"S": operation_id}, "record_key": {"S": "STATE"}},
            ConsistentRead=True,
        ).get("Item")
        if not state:
            return _response(404, {"error": "operation_not_found"})
        buyer_id = state.get("buyer_id", {}).get("S")
        merchant_id = state.get("merchant_id", {}).get("S")
        if not (
            (actor.has_role("buyer") and actor.actor_id == buyer_id)
            or (actor.has_role("merchant_owner") and actor.actor_id == state.get("merchant_owner_actor_id", {}).get("S") and actor.organization_id == merchant_id and merchant_id)
        ):
            return _response(403, {"error": "operation_participant_access_required"})
        passport = build_operation_passport(
            client=dynamodb, table_name=table_name, operation_id=operation_id
        )
        if passport.get("event_chain_status") != "VALID":
            return _response(409, {"error": "operation_evidence_chain_not_valid"})
        secret_text = _secret_value(secrets_client, model_gateway_secret_arn)
        config = json.loads(secret_text)
        if not isinstance(config, dict):
            return _response(503, {"error": "model_gateway_secret_invalid"})
        gateway = OpenAICompatibleGateway(
            endpoint=config.get("endpoint"),
            model=config.get("model"),
            api_key=config.get("api_key"),
        )
        task = (
            "Analyze this MESA operation and recommend the next evidence-backed coordination step. "
            "Do not authorize spending, place orders, reserve inventory, or claim fulfillment."
        )
        from mesa.agent_actions import AgentExternalActionDispatcher
        from mesa.mcp_runtime import MCPRuntime, MCPHttpTransport
        from mesa.iot_connector import IoTActuator, WebhookIoTAdapter
        from mesa.connector_hub import ConnectorHub

        owner_id = state.get("merchant_owner_actor_id", {}).get("S", "")
        if not owner_id and actor.has_role("merchant_owner"):
            owner_id = actor.actor_id
        if not owner_id:
            offer_id = state.get("offer_id", {}).get("S", "")
            if offer_id:
                offer_record = dynamodb.get_item(TableName=table_name, Key={
                    "operation_id": {"S": operation_id}, "record_key": {"S": "OFFER#" + offer_id},
                }, ConsistentRead=True).get("Item") or {}
                owner_id = offer_record.get("merchant_owner_actor_id", {}).get("S", "")
        authorization_id = state.get("authorization_id", {}).get("S", "")

        def mcp_server_loader(connector_owner: str, connector_id: str) -> dict[str, Any]:
            record = dynamodb.get_item(TableName=table_name, Key={
                "operation_id": {"S": "CONNECTOR#" + connector_owner},
                "record_key": {"S": "MCP#" + connector_id},
            }, ConsistentRead=True).get("Item")
            if not record or record.get("owner_id", {}).get("S") != connector_owner:
                raise RuntimeError("MCP connector is not registered to this owner.")
            reference = record.get("secret_reference", {}).get("S", "").removeprefix("secretsmanager:")
            credentials = json.loads(secrets_client.get_secret_value(SecretId=reference).get("SecretString") or "{}")
            token = credentials.get("bearer_token") or credentials.get("access_token") or credentials.get("api_key")
            if not isinstance(token, str) or not token:
                raise RuntimeError("MCP bearer credential is missing.")
            return {"server_url": record.get("server_url", {}).get("S", ""),
                    "bearer_token": token, "status": record.get("status", {}).get("S", "")}

        def mcp_trace_writer(**trace: Any) -> None:
            op_id = trace.get("operation_id") or operation_id
            event_type = trace.get("event_type")
            if not isinstance(event_type, str) or not event_type:
                raise RuntimeError("MCP trace event type is missing.")
            append_operation_event(
                dynamodb=dynamodb, table_name=table_name, operation_id=op_id,
                event_type=event_type, actor_id="agent:mcp-runtime",
                payload={k: v for k, v in trace.items() if k not in {"operation_id", "event_type"}},
            )

        mcp_runtime = MCPRuntime(
            hub=ConnectorHub(client=dynamodb, table_name=table_name),
            transport=MCPHttpTransport(), server_loader=mcp_server_loader,
            trace_writer=mcp_trace_writer,
        )

        def iot_connection() -> dict[str, Any]:
            if not owner_id:
                raise RuntimeError("Merchant connector owner is not known.")
            record = dynamodb.get_item(TableName=table_name, Key={
                "operation_id": {"S": "CONNECTOR#" + owner_id},
                "record_key": {"S": "CONNECTION#iot#primary"},
            }, ConsistentRead=True).get("Item")
            if not record or record.get("connection_status", {}).get("S") != "PENDING_VERIFICATION":
                raise RuntimeError("IoT connector is not registered and verified.")
            reference = record.get("secret_reference", {}).get("S", "").removeprefix("secretsmanager:")
            credentials = json.loads(secrets_client.get_secret_value(SecretId=reference).get("SecretString") or "{}")
            return credentials

        def iot_adapter_loader(device_id: str) -> Any:
            credentials = iot_connection()
            return WebhookIoTAdapter(
                endpoint=credentials["endpoint_url"], bearer_token=credentials["bearer_token"],
                device_secret=credentials["device_secret"],
            )

        def iot_secret_loader(device_id: str) -> str:
            return str(iot_connection()["device_secret"])

        def iot_authority_loader(op_id: str, auth_id: str) -> Mapping[str, Any]:
            current = dynamodb.get_item(TableName=table_name, Key={
                "operation_id": {"S": op_id}, "record_key": {"S": "STATE"},
            }, ConsistentRead=True).get("Item") or {}
            active = load_active_payment_authorization(
                client=dynamodb, table_name=table_name, operation_id=op_id,
                authorization_id=auth_id,
            )
            return {"operation_status": current.get("operation_status", {}).get("S"),
                    "payment_status": current.get("payment_status", {}).get("S"),
                    "authorization_active": active.get("authorization_id") == auth_id,
                    "authorization_id": auth_id}

        iot_actuator = IoTActuator(
            dynamodb=dynamodb, table_name=table_name,
            authority_loader=iot_authority_loader,
            append_event=lambda **entry: append_operation_event(
                dynamodb=dynamodb, table_name=table_name, **entry),
        )
        external_dispatcher = AgentExternalActionDispatcher(
            mcp_runtime=mcp_runtime, iot_actuator=iot_actuator,
            owner_id=owner_id, operation_id=operation_id,
            authorization_id=authorization_id,
            iot_adapter_loader=iot_adapter_loader, iot_secret_loader=iot_secret_loader,
        )
        run = AgentRuntime(max_handoffs=2, max_attempts=1).run(
            gateway=gateway,
            task=task,
            initial_agent="coordinator",
            context={"operation_id": operation_id, "passport": passport},
            external_action_executor=external_dispatcher,
        )
        event_hash = persist_agent_run(
            client=dynamodb, table_name=table_name, operation_id=operation_id, run=run,
            initiated_by={"actor_id": actor.actor_id, "role": actor.role,
                          "identity_provider": actor.identity_provider},
        )
        return _response(200, {
            "operation_id": operation_id,
            "run_id": run.run_id,
            "status": run.status,
            "executions": [{
                "execution_id": item.execution_id, "agent_id": item.agent_id,
                "status": item.status, "attempt": item.attempt,
                "provider": item.provider, "model": item.model,
                "model_version": item.model_version,
                "prompt_sha256": item.prompt_sha256,
                "response_sha256": item.response_sha256,
                "error_code": item.error_code,
            } for item in run.executions],
            "handoffs": [{
                "from_agent": item.from_agent, "to_agent": item.to_agent,
                "reason": item.reason, "created_at": item.created_at,
            } for item in run.handoffs],
            "final_output": dict(run.final_output),
            "blockers": list(run.blockers),
            "event_hash": event_hash,
            "epistemic_status": "INFERRED",
            "authority_granted": False,
            "payment_authorized": False,
            "inventory_reserved": False,
            "fulfillment_executed": False,
        })
    except json.JSONDecodeError:
        return _response(503, {"error": "model_gateway_secret_invalid_json"})
    except Exception:
        return _response(502, {"error": "agent_run_not_durably_completed"})


def get_operation_passport(
    event: Mapping[str, Any],
    *,
    dynamodb: Any,
    table_name: str,
) -> dict[str, Any]:
    """Return a passport only to the buyer or authorized owner recorded on the operation."""
    try:
        actor = actor_from_apigateway_event(event)
    except AuthenticationError:
        return _response(401, {"error": "authenticated_participant_required"})

    path_parameters = event.get("pathParameters")
    operation_id = path_parameters.get("operationId") if isinstance(path_parameters, dict) else None
    if not isinstance(operation_id, str) or not operation_id:
        return _response(400, {"error": "operation_id_required"})

    try:
        state = dynamodb.get_item(
            TableName=table_name,
            Key={
                "operation_id": {"S": operation_id},
                "record_key": {"S": "STATE"},
            },
            ConsistentRead=True,
        ).get("Item")
    except Exception:
        return _response(500, {"error": "operation_access_check_failed"})

    if not state:
        return _response(404, {"error": "operation_not_found"})

    buyer_id = state.get("buyer_id", {}).get("S")
    merchant_id = state.get("merchant_id", {}).get("S")
    merchant_owner_id = state.get("merchant_owner_actor_id", {}).get("S")
    is_evidence_admin = actor.has_role("evidence_admin")
    is_buyer = actor.has_role("buyer") and actor.actor_id == buyer_id
    is_payment_merchant_owner = (
        actor.has_role("merchant_owner")
        and actor.actor_id == merchant_owner_id
        and actor.organization_id == merchant_id
    )
    is_offer_merchant_owner = False
    if actor.has_role("merchant_owner"):
        try:
            offer_records = dynamodb.query(
                TableName=table_name,
                KeyConditionExpression="operation_id = :operation_id AND begins_with(record_key, :offer_prefix)",
                ExpressionAttributeValues={
                    ":operation_id": {"S": operation_id},
                    ":offer_prefix": {"S": "OFFER#"},
                },
                ConsistentRead=True,
            ).get("Items", [])
            is_offer_merchant_owner = any(
                item.get("merchant_id", {}).get("S") == actor.organization_id
                and item.get("merchant_owner_actor_id", {}).get("S") == actor.actor_id
                and item.get("offer_status", {}).get("S") == "CONFIRMED_BY_MERCHANT"
                for item in offer_records
            )
        except Exception:
            return _response(500, {"error": "operation_access_check_failed"})
    access_allowed = is_evidence_admin or is_buyer or is_payment_merchant_owner or is_offer_merchant_owner
    try:
        persist_passport_access_audit(
            client=dynamodb, table_name=table_name, actor_id=actor.actor_id,
            roles=sorted(actor.roles or {actor.role}), operation_id=operation_id,
            decision="ALLOW" if access_allowed else "DENY",
        )
    except Exception:
        if access_allowed:
            return _response(503, {"error": "passport_access_audit_not_durably_recorded"})
    if not access_allowed:
        return _response(403, {"error": "operation_participant_access_required"})

    try:
        passport = build_operation_passport(
            client=dynamodb,
            table_name=table_name,
            operation_id=operation_id,
        )
    except OperationNotFound:
        return _response(404, {"error": "operation_not_found"})
    except Exception:
        return _response(500, {"error": "passport_reconstruction_failed"})
    if merchant_owner_id:
        try:
            payment_connection = dynamodb.get_item(
                TableName=table_name,
                Key={"operation_id": {"S": f"CONNECTOR#{merchant_owner_id}"},
                     "record_key": {"S": "CONNECTION#pey#primary"}},
                ConsistentRead=True,
            ).get("Item")
            passport["merchant_payment_connection_status"] = (
                payment_connection.get("connection_status", {}).get("S", "NOT_REPORTED")
                if payment_connection else "NOT_OBSERVED"
            )
        except Exception:
            passport["merchant_payment_connection_status"] = "UNKNOWN"
    else:
        passport["merchant_payment_connection_status"] = "NOT_OBSERVED"
    return _response(200, passport)


def _dispatch(event: Mapping[str, Any], context: Any) -> dict[str, Any]:
    method = event.get("httpMethod")
    path = event.get("path")
    resource = event.get("resource")

    personal_route = resource or path
    if ((personal_route == "/personal-payments" and method in {"GET", "POST"})
            or (personal_route in {"/personal-payments/verify-account", "/personal-payments/reconcile", "/personal-payments/request-access", "/personal-payments/connect-account"} and method == "POST")):
        try:
            import boto3
            return personal_payments_endpoint(event, dynamodb=boto3.client("dynamodb"),
                table_name=os.environ["MESA_EVENTS_TABLE"], secrets_client=boto3.client("secretsmanager"))
        except Exception:
            return _response(503, {"error": "personal_payment_service_not_available"})

    if (path == "/profile" or resource == "/profile") and method in {"GET", "PUT"}:
        try:
            import boto3
            return profile_endpoint(event, dynamodb=boto3.client("dynamodb"), table_name=os.environ["MESA_EVENTS_TABLE"])
        except Exception:
            return _response(503, {"error": "profile_store_not_available"})

    if method == "GET" and (path == "/merchant-sales" or resource == "/merchant-sales"):
        try:
            import boto3
            return merchant_sales_endpoint(event, dynamodb=boto3.client("dynamodb"), table_name=os.environ["MESA_EVENTS_TABLE"])
        except Exception:
            return _response(503, {"error": "merchant_history_not_available"})

    if method == "GET" and (path == "/observatory" or resource == "/observatory"):
        try:
            import boto3
            table_name = os.environ["MESA_EVENTS_TABLE"]
            dynamodb = boto3.client("dynamodb")
        except Exception:
            return _response(503, {"error": "observatory_store_not_configured"})
        return observatory_endpoint(event, dynamodb=dynamodb, table_name=table_name)

    if method == "POST" and isinstance(path, str) and path.endswith("/public-evidence") and "/operations/" in path:
        try:
            import boto3
            table_name = os.environ["MESA_EVENTS_TABLE"]
            dynamodb = boto3.client("dynamodb")
        except Exception:
            return _response(503, {"error": "public_evidence_store_not_configured"})
        return publish_endpoint(event, dynamodb=dynamodb, table_name=table_name)

    if method == "POST" and isinstance(path, str) and path.startswith("/public/evidence/") and path.endswith("/revoke"):
        try:
            import boto3
            table_name = os.environ["MESA_EVENTS_TABLE"]
            dynamodb = boto3.client("dynamodb")
        except Exception:
            return _response(503, {"error": "public_evidence_store_not_configured"})
        reference = path.split("/")[-2]
        return revoke_public_endpoint(event, dynamodb=dynamodb, table_name=table_name, reference=reference)

    if method == "GET" and isinstance(path, str) and path.startswith("/public/evidence/"):
        try:
            import boto3
            table_name = os.environ["MESA_EVENTS_TABLE"]
            dynamodb = boto3.client("dynamodb")
        except Exception:
            return _response(503, {"error": "public_evidence_store_not_configured"})
        reference = path.rsplit("/", 1)[-1]
        return public_endpoint(event, dynamodb=dynamodb, table_name=table_name, reference=reference)
    if method == "GET" and (path == "/health" or resource == "/health"):
        return _response(200, {
            "service": "mesa-api",
            "status": "alive",
            "readiness": "account_scoped",
            "payment_availability": "ACCOUNT_VERIFICATION_REQUIRED",
            "production_payments_enabled": None,
            "payment_status_scope": "AUTHENTICATED_ACCOUNT_AND_OPERATION",
            "public_receipts": "AUTHORIZED_PUBLICATION_ONLY",
        })

    if method == "GET" and (path == "/needs" or resource == "/needs"):
        try:
            import boto3
            table_name = os.environ["MESA_EVENTS_TABLE"]
            dynamodb = boto3.client("dynamodb")
        except Exception:
            return _response(503, {"error": "need_store_not_configured"})
        return list_needs_endpoint(event, dynamodb=dynamodb, table_name=table_name)

    if method == "GET" and (
        resource == "/needs/{needId}/passport"
        or (isinstance(path, str) and path.startswith("/needs/") and path.endswith("/passport"))
    ):
        try:
            import boto3
            table_name = os.environ["MESA_EVENTS_TABLE"]
            dynamodb = boto3.client("dynamodb")
        except Exception:
            return _response(503, {"error": "need_store_not_configured"})
        return get_need_passport_endpoint(event, dynamodb=dynamodb, table_name=table_name)

    if method == "POST" and (
        resource == "/needs/{needId}/coordinate"
        or (isinstance(path, str) and path.startswith("/needs/") and path.endswith("/coordinate"))
    ):
        try:
            import boto3
            table_name = os.environ["MESA_EVENTS_TABLE"]
            model_secret_arn = os.environ["MESA_MODEL_GATEWAY_SECRET_ARN"]
            dynamodb = boto3.client("dynamodb")
            secrets_client = boto3.client("secretsmanager")
        except Exception:
            return _response(503, {"error": "need_coordination_not_configured"})
        return coordinate_need_endpoint(
            event, dynamodb=dynamodb, secrets_client=secrets_client,
            table_name=table_name, model_gateway_secret_arn=model_secret_arn,
        )

    if method == "POST" and (path == "/catalog/search" or resource == "/catalog/search"):
        try:
            actor_from_apigateway_event(event)
        except AuthenticationError:
            return _response(401, {"error": "authenticated_human_required"})
        try:
            body = json.loads(event.get("body") or "{}")
            if not isinstance(body, dict):
                raise ProductDiscoveryError("A JSON object is required.")
            result = discover_products(
                query=body.get("query"),
                store_url=body.get("store_url"),
                store_urls=body.get("store_urls"),
                country=body.get("country", "MX"),
                limit=body.get("limit", 10),
                preferences=body.get("preferences"),
                preference_mode=body.get("preference_mode", "PREFERRED"),
            )
        except (json.JSONDecodeError, ProductDiscoveryError, TypeError, ValueError) as exc:
            return _response(400, {"error": "product_search_rejected", "detail": str(exc)})
        except Exception:
            return _response(503, {"error": "product_search_not_completed"})
        return _response(200, result)

    if method == "POST" and (path == "/needs" or resource == "/needs"):
        try:
            import boto3
            table_name = os.environ["MESA_EVENTS_TABLE"]
            dynamodb = boto3.client("dynamodb")
        except Exception:
            return _response(503, {"error": "need_store_not_configured"})
        return create_need_endpoint(event, dynamodb=dynamodb, table_name=table_name)

    if method == "PATCH" and (
        resource == "/needs/{needId}/criticality"
        or (isinstance(path, str) and path.startswith("/needs/") and path.endswith("/criticality"))
    ):
        try:
            import boto3
            table_name = os.environ["MESA_EVENTS_TABLE"]
            dynamodb = boto3.client("dynamodb")
        except Exception:
            return _response(503, {"error": "need_store_not_configured"})
        return change_need_criticality_endpoint(event, dynamodb=dynamodb, table_name=table_name)

    if method == "POST" and (
        resource == "/needs/{needId}/search-result"
        or (isinstance(path, str) and path.startswith("/needs/") and path.endswith("/search-result"))
    ):
        try:
            import boto3
            table_name = os.environ["MESA_EVENTS_TABLE"]
            dynamodb = boto3.client("dynamodb")
        except Exception:
            return _response(503, {"error": "need_store_not_configured"})
        return record_need_search_result_endpoint(event, dynamodb=dynamodb, table_name=table_name)

    if method == "POST" and (
        resource == "/needs/{needId}/completion"
        or (isinstance(path, str) and path.startswith("/needs/") and path.endswith("/completion"))
    ):
        try:
            import boto3
            table_name = os.environ["MESA_EVENTS_TABLE"]
            dynamodb = boto3.client("dynamodb")
        except Exception:
            return _response(503, {"error": "need_store_not_configured"})
        return complete_need_endpoint(event, dynamodb=dynamodb, table_name=table_name)

    if method == "POST" and (path == "/operations" or resource == "/operations"):
        try:
            import boto3
            table_name = os.environ["MESA_EVENTS_TABLE"]
            dynamodb = boto3.client("dynamodb")
        except Exception:
            return _response(503, {"error": "operation_store_not_configured"})
        return create_operation_endpoint(event, dynamodb=dynamodb, table_name=table_name)




    if method == "POST" and (
        resource == "/operations/{operationId}/authorizations/{authorizationId}/revocations"
        or (isinstance(path, str) and path.endswith("/revocations") and "/operations/" in path)
    ):
        try:
            import boto3
            table_name = os.environ["MESA_EVENTS_TABLE"]
            dynamodb = boto3.client("dynamodb")
        except Exception:
            return _response(503, {"error": "operation_store_not_configured"})
        return revoke_buyer_payment_authorization_endpoint(event, dynamodb=dynamodb, table_name=table_name)

    if method == "POST" and (
        resource == "/merchants/{merchantId}/payment-account-consents/{consentId}/revocations"
        or (isinstance(path, str) and "/merchants/" in path and path.endswith("/revocations"))
    ):
        try:
            import boto3
            table_name = os.environ["MESA_EVENTS_TABLE"]
            dynamodb = boto3.client("dynamodb")
        except Exception:
            return _response(503, {"error": "operation_store_not_configured"})
        return revoke_merchant_account_consent_endpoint(event, dynamodb=dynamodb, table_name=table_name)

    if method == "POST" and (
        resource == "/merchants/{merchantId}/payment-account-consents"
        or (isinstance(path, str) and "/merchants/" in path and path.endswith("/payment-account-consents"))
    ):
        try:
            import boto3
            table_name = os.environ["MESA_EVENTS_TABLE"]
            dynamodb = boto3.client("dynamodb")
        except Exception:
            return _response(503, {"error": "operation_store_not_configured"})
        return create_merchant_account_consent_endpoint(event, dynamodb=dynamodb, table_name=table_name)

    if method == "POST" and (
        resource == "/operations/{operationId}/payment-qr"
        or (isinstance(path, str) and "/operations/" in path and path.endswith("/payment-qr"))
    ):
        try:
            import boto3
            table_name = os.environ["MESA_EVENTS_TABLE"]
            secrets_client = boto3.client("secretsmanager")
            dynamodb = boto3.client("dynamodb")
            params = event.get("pathParameters") or {}
            operation_id = params.get("operationId")
            operation_state = dynamodb.get_item(
                TableName=table_name,
                Key={"operation_id": {"S": operation_id}, "record_key": {"S": "STATE"}},
                ConsistentRead=True,
            ).get("Item") if operation_id else None
            merchant_id = operation_state.get("merchant_id", {}).get("S") if operation_state else None
            merchant_owner_actor_id = operation_state.get("merchant_owner_actor_id", {}).get("S") if operation_state else None
            api_key = None
            if merchant_id and merchant_owner_actor_id:
                saved_connection = dynamodb.get_item(
                    TableName=table_name,
                    Key={"operation_id": {"S": f"CONNECTOR#{merchant_owner_actor_id}"},
                         "record_key": {"S": "CONNECTION#pey#primary"}},
                    ConsistentRead=True,
                ).get("Item")
                if saved_connection and saved_connection.get("connection_status", {}).get("S") == "REVOKED":
                    return _response(409, {"error": "merchant_pey_connection_revoked"})
                if saved_connection and saved_connection.get("connection_status", {}).get("S") != "CONNECTED":
                    return _response(409, {"error": "merchant_pey_connection_not_verified"})
            if merchant_id:
                try:
                    merchant_secret = secrets_client.get_secret_value(
                        SecretId=f"mesa/merchants/{merchant_id}/pey/primary"
                    )
                    merchant_credentials = json.loads(merchant_secret.get("SecretString") or "{}")
                    api_key = merchant_credentials.get("api_key") or merchant_credentials.get("access_token")
                except Exception as secret_error:
                    error_code = getattr(secret_error, "response", {}).get("Error", {}).get("Code")
                    if error_code != "ResourceNotFoundException":
                        raise
            if not api_key:
                api_key = _secret_value(secrets_client, os.environ["PEY_API_KEY_SECRET_ARN"])
            if not isinstance(api_key, str) or not api_key:
                raise RuntimeError("Merchant Pey credentials are not available.")
            pey = PeyClient(api_key)
        except Exception:
            return _response(503, {"error": "payment_integration_not_configured"})
        return create_authorized_qr_endpoint(event, dynamodb=dynamodb, table_name=table_name, pey=pey)

    if method == "POST" and (
        resource == "/operations/{operationId}/offers/{offerId}/authorizations"
        or (isinstance(path, str) and "/operations/" in path and path.endswith("/authorizations"))
    ):
        try:
            import boto3
            table_name = os.environ["MESA_EVENTS_TABLE"]
            dynamodb = boto3.client("dynamodb")
            secrets_client = boto3.client("secretsmanager")
        except Exception:
            return _response(503, {"error": "operation_store_not_configured"})
        pey = None
        try:
            params = event.get("pathParameters") or {}
            operation_id, offer_id = params.get("operationId"), params.get("offerId")
            offer_record = dynamodb.get_item(TableName=table_name, Key={
                "operation_id": {"S": operation_id}, "record_key": {"S": "OFFER#" + offer_id}
            }, ConsistentRead=True).get("Item") if operation_id and offer_id else None
            merchant_id = offer_record.get("merchant_id", {}).get("S") if offer_record else None
            merchant_owner_id = offer_record.get("merchant_owner_actor_id", {}).get("S") if offer_record else None
            api_key = None
            if merchant_owner_id:
                connection = dynamodb.get_item(
                    TableName=table_name,
                    Key={"operation_id": {"S": f"CONNECTOR#{merchant_owner_id}"},
                         "record_key": {"S": "CONNECTION#pey#primary"}},
                    ConsistentRead=True,
                ).get("Item")
                if connection and connection.get("connection_status", {}).get("S") != "CONNECTED":
                    raise RuntimeError("Merchant Pey connection is not verified or is revoked.")
            if merchant_id:
                try:
                    secret = secrets_client.get_secret_value(SecretId=f"mesa/merchants/{merchant_id}/pey/primary")
                    credentials = json.loads(secret.get("SecretString") or "{}")
                    api_key = credentials.get("api_key") or credentials.get("access_token")
                except Exception as secret_error:
                    code = getattr(secret_error, "response", {}).get("Error", {}).get("Code")
                    if code != "ResourceNotFoundException":
                        raise
            if not api_key:
                api_key = _secret_value(secrets_client, os.environ["PEY_API_KEY_SECRET_ARN"])
            if isinstance(api_key, str) and api_key:
                pey = PeyClient(api_key)
        except Exception:
            pey = None
        return create_buyer_payment_authorization_endpoint(
            event, dynamodb=dynamodb, table_name=table_name, pey=pey
        )

    if method == "POST" and (
        resource == "/operations/{operationId}/catalog-assessments"
        or (isinstance(path, str) and "/operations/" in path and path.endswith("/catalog-assessments"))
    ):
        try:
            import boto3
            table_name = os.environ["MESA_EVENTS_TABLE"]
            dynamodb = boto3.client("dynamodb")
            secrets_client = boto3.client("secretsmanager")
        except Exception:
            return _response(503, {"error": "catalog_integration_not_configured"})
        return create_catalog_assessment_endpoint(
            event, dynamodb=dynamodb, secrets_client=secrets_client, table_name=table_name
        )

    if method == "POST" and (
        resource == "/operations/{operationId}/offers"
        or (isinstance(path, str) and "/operations/" in path and path.endswith("/offers"))
    ):
        try:
            import boto3
            table_name = os.environ["MESA_EVENTS_TABLE"]
            dynamodb = boto3.client("dynamodb")
        except Exception:
            return _response(503, {"error": "operation_store_not_configured"})
        return create_merchant_offer_endpoint(event, dynamodb=dynamodb, table_name=table_name)

    if method == "POST" and (path == "/connectors/verify" or resource == "/connectors/verify"):
        try:
            import boto3
            table_name = os.environ["MESA_EVENTS_TABLE"]
            dynamodb = boto3.client("dynamodb")
            secrets_client = boto3.client("secretsmanager")
        except Exception:
            return _response(503, {"error": "connection_verification_not_configured"})
        return verify_merchant_pey_connection_endpoint(
            event, dynamodb=dynamodb, secrets_client=secrets_client, table_name=table_name,
        )

    if method == "POST" and (path == "/connectors/revoke" or resource == "/connectors/revoke"):
        try:
            import boto3
            table_name = os.environ["MESA_EVENTS_TABLE"]
            dynamodb = boto3.client("dynamodb")
        except Exception:
            return _response(503, {"error": "connection_registry_not_configured"})
        return revoke_connection_endpoint(event, dynamodb=dynamodb, table_name=table_name)

    if method == "GET" and (path == "/connectors" or resource == "/connectors"):
        try:
            import boto3
            table_name = os.environ["MESA_EVENTS_TABLE"]
            dynamodb = boto3.client("dynamodb")
        except Exception:
            return _response(503, {"error": "connection_registry_not_configured"})
        return list_connections_endpoint(event, dynamodb=dynamodb, table_name=table_name)

    if method == "POST" and (path == "/connectors/credentials" or resource == "/connectors/credentials"):
        try:
            import boto3
            table_name = os.environ["MESA_EVENTS_TABLE"]
            dynamodb = boto3.client("dynamodb")
            secrets_client = boto3.client("secretsmanager")
        except Exception:
            return _response(503, {"error": "connection_settings_not_configured"})
        return save_connection_credentials_endpoint(
            event, dynamodb=dynamodb, secrets_client=secrets_client, table_name=table_name,
        )

    if method == "POST" and (path == "/connectors/discover" or resource == "/connectors/discover"):
        return discover_connector_endpoint(event)

    if method == "POST" and (path == "/connectors/store" or resource == "/connectors/store"):
        try:
            import boto3
            table_name = os.environ["MESA_EVENTS_TABLE"]
            dynamodb = boto3.client("dynamodb")
        except Exception:
            return _response(503, {"error": "store_connector_registry_not_configured"})
        return register_store_connector_endpoint(event, dynamodb=dynamodb, table_name=table_name)

    if method == "POST" and (path == "/connectors/mcp/handshake" or resource == "/connectors/mcp/handshake"):
        try:
            import boto3
            table_name = os.environ["MESA_EVENTS_TABLE"]
            dynamodb = boto3.client("dynamodb")
            secrets_client = boto3.client("secretsmanager")
        except Exception:
            return _response(503, {"error": "mcp_runtime_not_configured"})
        return mcp_handshake_endpoint(event, dynamodb=dynamodb, secrets_client=secrets_client, table_name=table_name)

    if method == "POST" and (path == "/connectors/mcp/call" or resource == "/connectors/mcp/call"):
        try:
            import boto3
            table_name = os.environ["MESA_EVENTS_TABLE"]
            dynamodb = boto3.client("dynamodb")
            secrets_client = boto3.client("secretsmanager")
        except Exception:
            return _response(503, {"error": "mcp_runtime_not_configured"})
        return mcp_tool_call_endpoint(event, dynamodb=dynamodb, secrets_client=secrets_client, table_name=table_name)

    if method == "POST" and (path == "/connectors/mcp" or resource == "/connectors/mcp"):
        try:
            import boto3
            table_name = os.environ["MESA_EVENTS_TABLE"]
            dynamodb = boto3.client("dynamodb")
        except Exception:
            return _response(503, {"error": "connector_registry_not_configured"})
        return register_mcp_server_endpoint(event, dynamodb=dynamodb, table_name=table_name)

    if method == "POST" and (
        resource == "/operations/{operationId}/fulfillment/{fulfillmentId}/confirm"
        or (isinstance(path, str) and "/operations/" in path and path.endswith("/confirm"))
    ):
        try:
            import boto3
            table_name = os.environ["MESA_EVENTS_TABLE"]
            dynamodb = boto3.client("dynamodb")
        except Exception:
            return _response(503, {"error": "fulfillment_store_not_configured"})
        return confirm_operation_fulfillment_endpoint(
            event, dynamodb=dynamodb, table_name=table_name,
        )

    if method == "POST" and (
        resource == "/operations/{operationId}/evidence"
        or (isinstance(path, str) and "/operations/" in path and path.endswith("/evidence"))
    ):
        try:
            import boto3
            table_name = os.environ["MESA_EVENTS_TABLE"]
            bucket_name = os.environ["MESA_EVIDENCE_BUCKET"]
            dynamodb = boto3.client("dynamodb")
            object_store = boto3.client("s3")
        except Exception:
            return _response(503, {"error": "evidence_vault_not_configured"})
        return store_operation_evidence_endpoint(
            event, dynamodb=dynamodb, object_store=object_store,
            table_name=table_name, bucket_name=bucket_name,
        )

    if method == "GET" and (
        resource == "/operations/{operationId}/evidence/{evidenceId}"
        or (isinstance(path, str) and "/operations/" in path and "/evidence/" in path)
    ):
        try:
            import boto3
            table_name = os.environ["MESA_EVENTS_TABLE"]
            bucket_name = os.environ["MESA_EVIDENCE_BUCKET"]
            dynamodb = boto3.client("dynamodb")
            object_store = boto3.client("s3")
        except Exception:
            return _response(503, {"error": "evidence_vault_not_configured"})
        return get_operation_evidence_endpoint(
            event, dynamodb=dynamodb, object_store=object_store,
            table_name=table_name, bucket_name=bucket_name,
        )

    if method == "POST" and (
        resource == "/operations/{operationId}/agent-runs"
        or (isinstance(path, str) and "/operations/" in path and path.endswith("/agent-runs"))
    ):
        try:
            import boto3
            table_name = os.environ["MESA_EVENTS_TABLE"]
            model_secret_arn = os.environ["MESA_MODEL_GATEWAY_SECRET_ARN"]
            dynamodb = boto3.client("dynamodb")
            secrets_client = boto3.client("secretsmanager")
        except Exception:
            return _response(503, {"error": "agent_runtime_not_configured"})
        return run_operation_agents_endpoint(
            event, dynamodb=dynamodb, secrets_client=secrets_client,
            table_name=table_name, model_gateway_secret_arn=model_secret_arn,
        )

    if method == "GET" and (
        resource == "/operations/{operationId}/passport"
        or (isinstance(path, str) and "/operations/" in path and path.endswith("/passport"))
    ):
        try:
            import boto3
            table_name = os.environ["MESA_EVENTS_TABLE"]
            dynamodb = boto3.client("dynamodb")
        except Exception:
            return _response(503, {"error": "operation_store_not_configured"})
        return get_operation_passport(event, dynamodb=dynamodb, table_name=table_name)


    if method == "POST" and (
        resource == "/merchants/{merchantId}/write-consents"
        or (isinstance(path, str) and "/merchants/" in path and path.endswith("/write-consents"))
    ):
        try:
            import boto3
            table_name = os.environ["MESA_EVENTS_TABLE"]
            dynamodb = boto3.client("dynamodb")
            secrets_client = boto3.client("secretsmanager")
        except Exception:
            return _response(503, {"error": "merchant_write_authority_not_configured",
                                   "write_execution": "NOT_AUTHORIZED"})
        return create_merchant_write_consent_endpoint(
            event, dynamodb=dynamodb, secrets_client=secrets_client, table_name=table_name)

    if method == "POST" and (
        resource == "/merchants/{merchantId}/write-consents/{consentId}/revocations"
        or (isinstance(path, str) and "/merchants/" in path and path.endswith("/write-consents/revocations"))
    ):
        try:
            import boto3
            table_name = os.environ["MESA_EVENTS_TABLE"]
            dynamodb = boto3.client("dynamodb")
        except Exception:
            return _response(503, {"error": "merchant_write_authority_not_configured",
                                   "write_execution": "NOT_AUTHORIZED"})
        return revoke_merchant_write_consent_endpoint(event, dynamodb=dynamodb, table_name=table_name)

    if method == "POST" and (
        resource == "/operations/{operationId}/fulfillment/execute"
        or (isinstance(path, str) and "/operations/" in path and path.endswith("/fulfillment/execute"))
    ):
        try:
            import boto3
            table_name = os.environ["MESA_EVENTS_TABLE"]
            dynamodb = boto3.client("dynamodb")
            secrets_client = boto3.client("secretsmanager")
        except Exception:
            return _response(503, {"error": "commerce_fulfillment_not_configured",
                                   "write_execution": "NOT_AUTHORIZED"})
        return execute_commerce_fulfillment_endpoint(
            event, dynamodb=dynamodb, secrets_client=secrets_client, table_name=table_name)


    if method == "POST" and (
        resource == "/merchants/{merchantId}/shopify/install"
        or (isinstance(path, str) and "/merchants/" in path and path.endswith("/shopify/install"))
    ):
        try:
            import boto3
            table_name = os.environ["MESA_EVENTS_TABLE"]
            dynamodb = boto3.client("dynamodb")
            secrets_client = boto3.client("secretsmanager")
        except Exception:
            return _response(503, {"error": "shopify_oauth_not_configured"})
        return start_shopify_oauth_endpoint(
            event, dynamodb=dynamodb, secrets_client=secrets_client, table_name=table_name)

    if method == "GET" and (
        resource == "/connectors/shopify/callback"
        or path == "/connectors/shopify/callback"
    ):
        try:
            import boto3
            table_name = os.environ["MESA_EVENTS_TABLE"]
            dynamodb = boto3.client("dynamodb")
            secrets_client = boto3.client("secretsmanager")
        except Exception:
            return _response(503, {"error": "shopify_oauth_not_configured"})
        return finish_shopify_oauth_endpoint(
            event, dynamodb=dynamodb, secrets_client=secrets_client, table_name=table_name)

    if method == "POST" and (path == "/webhooks/shopify" or resource == "/webhooks/shopify"):
        try:
            import boto3
            table_name = os.environ["MESA_EVENTS_TABLE"]
            dynamodb = boto3.client("dynamodb")
            secrets_client = boto3.client("secretsmanager")
        except Exception:
            return _response(503, {"error": "commerce_webhook_not_configured"})
        return commerce_webhook_endpoint(event, dynamodb=dynamodb, secrets_client=secrets_client,
                                         table_name=table_name, provider="shopify")

    if method == "POST" and (path == "/webhooks/woocommerce" or resource == "/webhooks/woocommerce"):
        try:
            import boto3
            table_name = os.environ["MESA_EVENTS_TABLE"]
            dynamodb = boto3.client("dynamodb")
            secrets_client = boto3.client("secretsmanager")
        except Exception:
            return _response(503, {"error": "commerce_webhook_not_configured"})
        return commerce_webhook_endpoint(event, dynamodb=dynamodb, secrets_client=secrets_client,
                                         table_name=table_name, provider="woocommerce")

    if method == "POST" and (path == "/webhooks/pey" or resource == "/webhooks/pey"):
        try:
            import boto3

            table_name = os.environ["MESA_EVENTS_TABLE"]
            secrets_client = boto3.client("secretsmanager")
            webhook_secret = _secret_value(
                secrets_client, os.environ["PEY_WEBHOOK_SECRET_ARN"]
            )
            api_key = _secret_value(
                secrets_client, os.environ["PEY_API_KEY_SECRET_ARN"]
            )
            dynamodb = boto3.client("dynamodb")
            # Use the persisted operation merchant to select its Pey API key.
            # The unverified body is used only for secret routing; the signature
            # is still verified before any provider read or payment mutation.
            try:
                routing_payload = json.loads(api_gateway_raw_body(event))
                routing_metadata = routing_payload.get("metadata", {}) if isinstance(routing_payload, dict) else {}
                routing_operation_id = routing_metadata.get("mesaOperationId") if isinstance(routing_metadata, dict) else None
                if isinstance(routing_operation_id, str) and routing_operation_id:
                    routing_state = dynamodb.get_item(
                        TableName=table_name,
                        Key={"operation_id": {"S": routing_operation_id}, "record_key": {"S": "STATE"}},
                        ConsistentRead=True,
                    ).get("Item")
                    routing_merchant_id = routing_state.get("merchant_id", {}).get("S") if routing_state else None
                    if isinstance(routing_merchant_id, str) and routing_merchant_id:
                        try:
                            merchant_secret = secrets_client.get_secret_value(
                                SecretId=f"mesa/merchants/{routing_merchant_id}/pey/primary"
                            )
                            merchant_credentials = json.loads(merchant_secret.get("SecretString") or "{}")
                            merchant_api_key = merchant_credentials.get("api_key") or merchant_credentials.get("access_token")
                            merchant_webhook_secret = merchant_credentials.get("webhook_secret")
                            if isinstance(merchant_api_key, str) and merchant_api_key:
                                api_key = merchant_api_key
                            if isinstance(merchant_webhook_secret, str) and merchant_webhook_secret:
                                webhook_secret = merchant_webhook_secret
                        except Exception as secret_error:
                            error_code = getattr(secret_error, "response", {}).get("Error", {}).get("Code")
                            if error_code != "ResourceNotFoundException":
                                raise
            except (UnicodeDecodeError, json.JSONDecodeError, TypeError):
                # The normal verifier classifies malformed payloads.
                pass
            pey = PeyClient(api_key)
        except Exception:
            return _response(503, {"error": "payment_integration_not_configured"})

        return process_pey_webhook(
            event,
            dynamodb=dynamodb,
            pey=pey,
            webhook_secret=webhook_secret,
            table_name=table_name,
            secrets_client=secrets_client,
        )

    return _response(404, {"error": "not_found"})



def handler(event: Mapping[str, Any], context: Any) -> dict[str, Any]:
    """Dispatch a request and reflect CORS only for configured production origins."""
    response = _dispatch(event, context)
    return apply_request_cors(response, event)
