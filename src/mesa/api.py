"""API Gateway Lambda entry point for health and signed Pey QR webhooks."""
from __future__ import annotations

import base64
import binascii
import json
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from uuid import uuid4
import os
from typing import Any, Mapping

from mesa.auth import AuthenticationError, actor_from_apigateway_event
from mesa.passport import OperationNotFound, build_operation_passport
from mesa.operation_creation import OperationCreationConflict, OperationInputError, create_buyer_operation
from mesa.merchant_offers import MerchantOfferError, create_merchant_offer
from mesa.contracts import PaymentAuthorization
from mesa.payment_authorizations import BuyerAuthorizationError, persist_payment_authorization
from mesa.payments import PaymentMismatch, record_verified_payment
from mesa.pey_client import PeyClient
from mesa.pey_normalizer import PeyPayloadError, normalize_qr_payment
from mesa.webhook_receipts import get_webhook_receipt_classification, persist_webhook_receipt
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


def process_pey_webhook(
    event: Mapping[str, Any],
    *,
    dynamodb: Any,
    pey: PeyClient,
    webhook_secret: str,
    table_name: str,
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
        # Pey/API/DynamoDB transient or unknown errors are not ACKed; provider retries.
        return _response(500, {"error": "webhook_processing_not_durably_completed"})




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
    if actor.role != "buyer":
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
    return _response(201, result)




def create_buyer_payment_authorization_endpoint(
    event: Mapping[str, Any],
    *,
    dynamodb: Any,
    table_name: str,
) -> dict[str, Any]:
    """Persist buyer approval for the exact, currently confirmed merchant offer."""
    try:
        actor = actor_from_apigateway_event(event)
    except AuthenticationError:
        return _response(401, {"error": "authenticated_buyer_required"})
    if actor.role != "buyer":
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
            authorization_id=str(uuid4()),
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
        persist_payment_authorization(
            client=dynamodb,
            table_name=table_name,
            buyer=actor,
            authorization=authorization,
            source_reference="cognito:sub",
            now=now,
        )
    except (ValueError, KeyError, InvalidOperation) as exc:
        return _response(400, {"error": "payment_authorization_rejected", "detail": str(exc)})
    except Exception:
        return _response(500, {"error": "payment_authorization_not_durably_completed"})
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
    if actor.role != "merchant_owner":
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
    return _response(201, result)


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
    is_buyer = actor.role == "buyer" and actor.actor_id == buyer_id
    is_payment_merchant_owner = (
        actor.role == "merchant_owner"
        and actor.actor_id == merchant_owner_id
        and actor.organization_id == merchant_id
    )
    is_offer_merchant_owner = False
    if actor.role == "merchant_owner":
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
    if not (is_buyer or is_payment_merchant_owner or is_offer_merchant_owner):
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
    return _response(200, passport)


def handler(event: Mapping[str, Any], context: Any) -> dict[str, Any]:
    method = event.get("httpMethod")
    path = event.get("path")
    resource = event.get("resource")

    if method == "GET" and (path == "/health" or resource == "/health"):
        return _response(200, {
            "service": "mesa-api",
            "status": "alive",
            "readiness": "incomplete",
            "production_payments_enabled": False,
        })

    if method == "POST" and (path == "/operations" or resource == "/operations"):
        try:
            import boto3
            table_name = os.environ["MESA_EVENTS_TABLE"]
            dynamodb = boto3.client("dynamodb")
        except Exception:
            return _response(503, {"error": "operation_store_not_configured"})
        return create_operation_endpoint(event, dynamodb=dynamodb, table_name=table_name)


    if method == "POST" and (
        resource == "/operations/{operationId}/offers/{offerId}/authorizations"
        or (isinstance(path, str) and "/operations/" in path and path.endswith("/authorizations"))
    ):
        try:
            import boto3
            table_name = os.environ["MESA_EVENTS_TABLE"]
            dynamodb = boto3.client("dynamodb")
        except Exception:
            return _response(503, {"error": "operation_store_not_configured"})
        return create_buyer_payment_authorization_endpoint(event, dynamodb=dynamodb, table_name=table_name)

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
            pey = PeyClient(api_key)
        except Exception:
            return _response(503, {"error": "payment_integration_not_configured"})

        return process_pey_webhook(
            event,
            dynamodb=dynamodb,
            pey=pey,
            webhook_secret=webhook_secret,
            table_name=table_name,
        )

    return _response(404, {"error": "not_found"})
