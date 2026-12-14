"""Authorized QR creation with a durable pre-call intent and no blind POST retries."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
from typing import Any

from mesa.authorization import authorize_charge
from mesa.contracts import Actor, Offer, PaymentAuthorization
from mesa.merchant_accounts import load_active_merchant_payment_account_consent
from mesa.payment_authorizations import load_active_payment_authorization
from mesa.pey_client import PeyApiError, PeyClient, PeyQr


class QrCreationConflict(RuntimeError):
    """An operation already has a QR creation attempt or is not eligible."""


def create_authorized_qr(
    *,
    dynamodb: Any,
    table_name: str,
    pey: PeyClient,
    actor: Actor,
    offer: Offer,
    authorization: PaymentAuthorization,
    merchant_account_consent_id: str,
    concept: str,
    num_ref: str,
    merchant_owner: Actor | None = None,
    merchant_owner_actor_id: str | None = None,
    expiration_seconds: int = 600,
    now: datetime | None = None,
) -> PeyQr:
    """Authorize, durably reserve the operation, then create exactly one QR.

    A network timeout after the provider may have accepted POST /codi/qr is marked
    CREATION_UNKNOWN. This function never retries that POST. Reconciliation must
    use provider evidence or an operator decision before another request is made.
    """
    instant = now or datetime.now(timezone.utc)
    authorize_charge(actor=actor, offer=offer, authorization=authorization, now=instant)
    if actor.verified_at.utcoffset() is None or actor.verified_at > instant or not actor.contact_reference.strip():
        raise QrCreationConflict("Buyer identity verification is missing or not yet valid.")
    try:
        buyer_consent = load_active_payment_authorization(
            client=dynamodb,
            table_name=table_name,
            operation_id=offer.operation_id,
            authorization_id=authorization.authorization_id,
        )
    except ValueError as exc:
        raise QrCreationConflict("Persisted buyer authorization is missing or revoked.") from exc
    expected_buyer_consent = {
        "buyer_id": actor.actor_id,
        "offer_id": offer.offer_id,
        "merchant_id": offer.merchant_id,
        "amount": format(offer.amount, "f"),
        "currency": offer.currency.upper(),
        "purpose": authorization.purpose,
        "authorized_at": authorization.authorized_at.astimezone(timezone.utc).isoformat(),
        "expires_at": authorization.expires_at.astimezone(timezone.utc).isoformat(),
    }
    if any(buyer_consent.get(key) != value for key, value in expected_buyer_consent.items()):
        raise QrCreationConflict("Persisted buyer authorization does not match the current offer and authorization.")
    if merchant_owner is not None:
        if not merchant_owner.has_role("merchant_owner") or merchant_owner.organization_id != offer.merchant_id:
            raise QrCreationConflict("Authenticated merchant owner does not match the offer merchant.")
        merchant_owner_actor_id = merchant_owner.actor_id
    if not isinstance(merchant_owner_actor_id, str) or not merchant_owner_actor_id.strip():
        raise QrCreationConflict("Persisted merchant-owner consent identity is required.")
    if not merchant_account_consent_id.strip():
        raise QrCreationConflict("A persisted merchant account consent reference is required.")
    if offer.currency.upper() != "MXN":
        raise QrCreationConflict("Pey CoDi QR payments are denominated in MXN.")
    if not concept or len(concept) > 40:
        raise QrCreationConflict("Pey concept must contain 1 to 40 characters.")
    if not (1 <= len(num_ref) <= 7 and num_ref.isdigit()):
        raise QrCreationConflict("Pey numRef must contain 1 to 7 digits.")
    if expiration_seconds < 360:
        raise QrCreationConflict("Pey QR expiration must be at least 360 seconds.")
    # Load the immutable consent and confirm that it has not been revoked.
    try:
        merchant_consent = load_active_merchant_payment_account_consent(
            client=dynamodb,
            table_name=table_name,
            merchant_id=offer.merchant_id,
            consent_id=merchant_account_consent_id,
        )
    except ValueError as exc:
        raise QrCreationConflict("Merchant account consent is missing or revoked.") from exc
    if merchant_consent["owner_actor_id"] != merchant_owner_actor_id:
        raise QrCreationConflict("Stored merchant account consent owner does not match the offer merchant authorization.")
    if merchant_consent.get("operation_id_scope") != offer.operation_id or merchant_consent.get("offer_id_scope") != offer.offer_id:
        raise QrCreationConflict("Merchant consent is not scoped to this exact operation and confirmed offer.")
    if merchant_consent.get("authorized_amount") != format(offer.amount, "f") or merchant_consent.get("authorized_currency") != offer.currency.upper():
        raise QrCreationConflict("Merchant consent amount or currency does not exactly match the confirmed offer.")
    merchant_consent_expiry = datetime.fromisoformat(merchant_consent["expires_at"])
    if merchant_consent_expiry.utcoffset() is None or not instant < merchant_consent_expiry:
        raise QrCreationConflict("Merchant account consent is expired or has an invalid expiry.")
    merchant_bank_account_id = merchant_consent["bank_account_id"]
    merchant_declared_legal_name = merchant_consent["declared_legal_name"]
    merchant_account_authorized_at = datetime.fromisoformat(merchant_consent["authorized_at"])
    merchant_owner_verified_at = datetime.fromisoformat(merchant_consent["owner_verified_at"])
    if merchant_account_authorized_at.utcoffset() is None or merchant_account_authorized_at > instant or merchant_owner_verified_at.utcoffset() is None or merchant_owner_verified_at > merchant_account_authorized_at:
        raise QrCreationConflict("Merchant account consent timestamp is invalid.")
    merchant_account_authorization_source = merchant_consent["source_reference"]
    buyer_authorization_source_reference = buyer_consent["source_reference"]

    # Read back the destination before reserving or issuing a charge.
    bank_account = pey.get_bank_account(merchant_bank_account_id)
    normalize = lambda value: " ".join(value.casefold().split())
    if bank_account.codi_status != "ACTIVE":
        raise QrCreationConflict("Merchant's bank account is not active for CoDi.")
    if normalize(bank_account.account_holder_name) != normalize(merchant_declared_legal_name):
        raise QrCreationConflict("Pey account holder does not match the merchant's declared legal name.")

    reservation_time = now or datetime.now(timezone.utc)
    if not (authorization.authorized_at <= reservation_time < authorization.expires_at):
        raise QrCreationConflict("Buyer authorization expired before QR creation could be reserved.")
    if not (offer.observed_at <= reservation_time < offer.expires_at):
        raise QrCreationConflict("Merchant offer expired before QR creation could be reserved.")
    if merchant_account_authorized_at > reservation_time:
        raise QrCreationConflict("Merchant account consent is not yet valid.")

    created_at = reservation_time.astimezone(timezone.utc).isoformat()
    state_key = {
        "operation_id": {"S": offer.operation_id},
        "record_key": {"S": "STATE"},
    }
    intent_key = {
        "operation_id": {"S": offer.operation_id},
        "record_key": {"S": "PAYMENT#INTENT"},
    }
    idempotency_key = hashlib.sha256(f"mesa:codi-qr:{offer.operation_id}:{authorization.authorization_id}:{offer.offer_id}:{merchant_account_consent_id}".encode()).hexdigest()
    state_item = {
        **state_key,
        "merchant_id": {"S": offer.merchant_id},
        "buyer_id": {"S": actor.actor_id},
        "merchant_owner_actor_id": {"S": merchant_owner_actor_id},
        "merchant_account_consent_id": {"S": merchant_account_consent_id},
        "merchant_account_authorized_at": {"S": merchant_account_authorized_at.astimezone(timezone.utc).isoformat()},
        "merchant_account_authorization_source": {"S": merchant_account_authorization_source},
        "merchant_owner_verified_at": {"S": merchant_owner_verified_at.astimezone(timezone.utc).isoformat()},
        "buyer_verified_at": {"S": actor.verified_at.astimezone(timezone.utc).isoformat()},
        "buyer_authorization_source_reference": {"S": buyer_authorization_source_reference},
        "authorization_id": {"S": authorization.authorization_id},
        "offer_id": {"S": offer.offer_id},
        "payment_status": {"S": "CREATION_PENDING"},
        "fulfillment_status": {"S": "HELD"},
        "expected_merchant_id": {"S": offer.merchant_id},
        "expected_qr_id": {"S": "NOT_ISSUED"},
        "expected_amount": {"S": format(offer.amount, "f")},
        "expected_currency": {"S": offer.currency.upper()},
        "merchant_bank_account_id": {"S": merchant_bank_account_id},
        "created_at": {"S": created_at},
    }
    intent_item = {
        **intent_key,
        "intent_status": {"S": "CREATING"},
        "idempotency_key": {"S": idempotency_key},
        "operation_id": {"S": offer.operation_id},
        "merchant_id": {"S": offer.merchant_id},
        "buyer_id": {"S": actor.actor_id},
        "merchant_owner_actor_id": {"S": merchant_owner_actor_id},
        "merchant_account_consent_id": {"S": merchant_account_consent_id},
        "merchant_account_authorized_at": {"S": merchant_account_authorized_at.astimezone(timezone.utc).isoformat()},
        "merchant_account_authorization_source": {"S": merchant_account_authorization_source},
        "merchant_owner_verified_at": {"S": merchant_owner_verified_at.astimezone(timezone.utc).isoformat()},
        "buyer_verified_at": {"S": actor.verified_at.astimezone(timezone.utc).isoformat()},
        "buyer_authorization_source_reference": {"S": buyer_authorization_source_reference},
        "merchant_declared_legal_name": {"S": merchant_declared_legal_name},
        "authorization_id": {"S": authorization.authorization_id},
        "authorization_authorized_at": {"S": authorization.authorized_at.astimezone(timezone.utc).isoformat()},
        "authorization_expires_at": {"S": authorization.expires_at.astimezone(timezone.utc).isoformat()},
        "authorization_purpose": {"S": authorization.purpose},
        "offer_id": {"S": offer.offer_id},
        "offer_description": {"S": offer.description},
        "offer_observed_at": {"S": offer.observed_at.astimezone(timezone.utc).isoformat()},
        "offer_expires_at": {"S": offer.expires_at.astimezone(timezone.utc).isoformat()},
        "offer_source_reference": {"S": offer.source_reference},
        "amount": {"S": format(offer.amount, "f")},
        "currency": {"S": offer.currency.upper()},
        "bank_account_id": {"S": merchant_bank_account_id},
        "account_holder_name": {"S": merchant_declared_legal_name},
        "concept": {"S": concept},
        "num_ref": {"S": num_ref},
        "expiration_seconds": {"N": str(expiration_seconds)},
        "created_at": {"S": created_at},
    }
    try:
        dynamodb.transact_write_items(
            TransactItems=[
                {
                    "ConditionCheck": {
                        "TableName": table_name,
                        "Key": {
                            "operation_id": {"S": offer.operation_id},
                            "record_key": {"S": "AUTH#" + authorization.authorization_id},
                        },
                        "ConditionExpression": (
                            "buyer_id = :buyer AND offer_id = :offer AND merchant_id = :merchant "
                            "AND amount = :amount AND currency = :currency "
                            "AND authorized_at = :authorized_at AND expires_at = :expires_at"
                        ),
                        "ExpressionAttributeValues": {
                            ":buyer": {"S": actor.actor_id},
                            ":offer": {"S": offer.offer_id},
                            ":merchant": {"S": offer.merchant_id},
                            ":amount": {"S": format(offer.amount, "f")},
                            ":currency": {"S": offer.currency.upper()},
                            ":authorized_at": {"S": authorization.authorized_at.astimezone(timezone.utc).isoformat()},
                            ":expires_at": {"S": authorization.expires_at.astimezone(timezone.utc).isoformat()},
                        },
                    }
                },
                {
                    "ConditionCheck": {
                        "TableName": table_name,
                        "Key": {
                            "operation_id": {"S": offer.operation_id},
                            "record_key": {"S": "AUTH_REVOCATION#" + authorization.authorization_id},
                        },
                        "ConditionExpression": "attribute_not_exists(operation_id)",
                    }
                },
                {
                    "ConditionCheck": {
                        "TableName": table_name,
                        "Key": {
                            "operation_id": {"S": "MERCHANT#" + offer.merchant_id},
                            "record_key": {"S": "ACCOUNT_AUTH#" + merchant_account_consent_id},
                        },
                        "ConditionExpression": (
                            "owner_actor_id = :owner AND bank_account_id = :bank "
                            "AND declared_legal_name = :legal_name "
                            "AND operation_id_scope = :operation AND offer_id_scope = :offer "
                            "AND authorized_amount = :amount AND authorized_currency = :currency "
                            "AND expires_at = :consent_expiry AND owner_verified_at = :owner_verified"
                        ),
                        "ExpressionAttributeValues": {
                            ":owner": {"S": merchant_owner_actor_id},
                            ":bank": {"S": merchant_bank_account_id},
                            ":legal_name": {"S": merchant_declared_legal_name},
                            ":operation": {"S": offer.operation_id},
                            ":offer": {"S": offer.offer_id},
                            ":amount": {"S": format(offer.amount, "f")},
                            ":currency": {"S": offer.currency.upper()},
                            ":consent_expiry": {"S": merchant_consent["expires_at"]},
                            ":owner_verified": {"S": merchant_consent["owner_verified_at"]},
                        },
                    }
                },
                {
                    "ConditionCheck": {
                        "TableName": table_name,
                        "Key": {
                            "operation_id": {"S": "MERCHANT#" + offer.merchant_id},
                            "record_key": {"S": "ACCOUNT_AUTH_REVOCATION#" + merchant_account_consent_id},
                        },
                        "ConditionExpression": "attribute_not_exists(operation_id)",
                    }
                },
                {
                    "Update": {
                        "TableName": table_name,
                        "Key": state_key,
                        "UpdateExpression": "SET #f0 = :v0, #f1 = :v1, #f2 = :v2, #f3 = :v3, #f4 = :v4, #f5 = :v5, #f6 = :v6, #f7 = :v7, #f8 = :v8, #f9 = :v9, #f10 = :v10, #f11 = :v11, #f12 = :v12, #f13 = :v13, #f14 = :v14, #f15 = :v15, #f16 = :v16, #f17 = :v17, #f18 = :v18",
                        "ConditionExpression": (
                            "buyer_id = :existing_buyer AND payment_status = :not_ready "
                            "AND fulfillment_status = :held AND attribute_not_exists(merchant_id)"
                        ),
                        "ExpressionAttributeNames": {"#f0":"merchant_id","#f1":"buyer_id","#f2":"merchant_owner_actor_id","#f3":"merchant_account_consent_id","#f4":"merchant_account_authorized_at","#f5":"merchant_account_authorization_source","#f6":"merchant_owner_verified_at","#f7":"buyer_verified_at","#f8":"buyer_authorization_source_reference","#f9":"authorization_id","#f10":"offer_id","#f11":"payment_status","#f12":"fulfillment_status","#f13":"expected_merchant_id","#f14":"expected_qr_id","#f15":"expected_amount","#f16":"expected_currency","#f17":"merchant_bank_account_id","#f18":"created_at"},
                        "ExpressionAttributeValues": {
                            ":v0": state_item["merchant_id"],
                            ":v1": state_item["buyer_id"],
                            ":v2": state_item["merchant_owner_actor_id"],
                            ":v3": state_item["merchant_account_consent_id"],
                            ":v4": state_item["merchant_account_authorized_at"],
                            ":v5": state_item["merchant_account_authorization_source"],
                            ":v6": state_item["merchant_owner_verified_at"],
                            ":v7": state_item["buyer_verified_at"],
                            ":v8": state_item["buyer_authorization_source_reference"],
                            ":v9": state_item["authorization_id"],
                            ":v10": state_item["offer_id"],
                            ":v11": state_item["payment_status"],
                            ":v12": state_item["fulfillment_status"],
                            ":v13": state_item["expected_merchant_id"],
                            ":v14": state_item["expected_qr_id"],
                            ":v15": state_item["expected_amount"],
                            ":v16": state_item["expected_currency"],
                            ":v17": state_item["merchant_bank_account_id"],
                            ":v18": state_item["created_at"],
                            ":existing_buyer": {"S": actor.actor_id},
                            ":not_ready": {"S": "NOT_READY"},
                            ":held": {"S": "HELD"},
                        },
                    }
                },
                {
                    "Put": {
                        "TableName": table_name,
                        "Item": intent_item,
                        "ConditionExpression": "attribute_not_exists(operation_id) AND attribute_not_exists(record_key)",
                    }
                },
            ]
        )
    except dynamodb.exceptions.TransactionCanceledException as exc:
        raise QrCreationConflict("This operation already has a state or payment-creation intent.") from exc

    try:
        qr = pey.create_qr(
            amount=offer.amount,
            concept=concept,
            bank_account_id=merchant_bank_account_id,
            expected_account_holder_name=merchant_declared_legal_name,
            operation_id=offer.operation_id,
            authorization_id=authorization.authorization_id,
            offer_id=offer.offer_id,
            num_ref=num_ref,
            expiration_seconds=expiration_seconds,
            verified_bank_account=bank_account,
            idempotency_key=idempotency_key,
        )
    except Exception as exc:
        # Explicit client-side validation and provider 4xx/429/503 responses are known failures.
        # Transport failures and 5xx remain ambiguous because the provider may have accepted the POST.
        known_failure = isinstance(exc, ValueError) or (
            isinstance(exc, PeyApiError)
            and exc.status_code is not None
            and 400 <= exc.status_code < 500
            and exc.status_code != 408
        )
        failure_status = "CREATION_FAILED" if known_failure else "CREATION_UNKNOWN"
        try:
            dynamodb.transact_write_items(
                TransactItems=[
                    {
                        "Update": {
                            "TableName": table_name,
                            "Key": state_key,
                            "UpdateExpression": "SET payment_status = :failure_status",
                            "ConditionExpression": "payment_status = :creating",
                            "ExpressionAttributeValues": {
                                ":failure_status": {"S": failure_status},
                                ":creating": {"S": "CREATION_PENDING"},
                            },
                        }
                    },
                    {
                        "Update": {
                            "TableName": table_name,
                            "Key": intent_key,
                            "UpdateExpression": "SET intent_status = :failure_status, failure_class = :failure",
                            "ConditionExpression": "intent_status = :creating",
                            "ExpressionAttributeValues": {
                                ":failure_status": {"S": failure_status},
                                ":creating": {"S": "CREATING"},
                                ":failure": {"S": type(exc).__name__},
                            },
                        }
                    },
                ]
            )
        except Exception as persistence_exc:
            raise QrCreationConflict(
                "QR creation outcome and its durable state both require reconciliation."
            ) from persistence_exc
        raise QrCreationConflict(
            f"QR creation outcome is {failure_status}; do not retry automatically. Reconcile with Pey first."
        ) from exc

    image = getattr(qr, "qr_image_base64", None)
    # Only retain a bounded provider image; QR text remains the source payload.
    image = image if isinstance(image, str) and 0 < len(image) <= 120000 else None
    try:
        dynamodb.transact_write_items(
            TransactItems=[
                {
                    "Update": {
                        "TableName": table_name,
                        "Key": state_key,
                        "UpdateExpression": (
                            "SET payment_status = :pending, expected_qr_id = :qr, "
                            "codi_qr_id = :qr, qr_created_at = :created"
                        ),
                        "ConditionExpression": "payment_status = :creating",
                        "ExpressionAttributeValues": {
                            ":pending": {"S": "PENDING"},
                            ":creating": {"S": "CREATION_PENDING"},
                            ":qr": {"S": qr.qr_id},
                            ":created": {"S": datetime.now(timezone.utc).isoformat()},
                        },
                    }
                },
                {
                    "Update": {
                        "TableName": table_name,
                        "Key": intent_key,
                        "UpdateExpression": (
                            "SET intent_status = :created, qr_id = :qr, qr_string = :qr_string" +
                            (", qr_image_base64 = :qr_image" if image else "")
                        ),
                        "ConditionExpression": "intent_status = :creating",
                        "ExpressionAttributeValues": {
                            ":created": {"S": "QR_CREATED"},
                            ":creating": {"S": "CREATING"},
                            ":qr": {"S": qr.qr_id},
                            ":qr_string": {"S": qr.qr_string},
                            **({":qr_image": {"S": image}} if image else {}),
                        },
                    }
                },
            ]
        )
    except Exception as exc:
        # QR exists at Pey but local operation is not safely activated.
        # Do not create another QR; webhook will remain unprocessable until reconciliation.
        raise QrCreationConflict(
            "Pey created the QR, but MESA could not durably activate its payment state. Reconcile; do not recreate."
        ) from exc
    return qr
