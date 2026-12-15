"""Owner-scoped personal CoDi requests; no merchant offer, custody or debit.

Only an operator-provisioned, provider-authorized account secret can enable this
flow. A buyer cannot self-assign a beneficiary or use the platform's global key.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Mapping

from mesa.auth import AuthenticationError, actor_from_apigateway_event
from mesa.cors import default_cors_headers
from mesa.pey_client import PeyApiError, PeyClient

MAX_AMOUNT = Decimal("10000.00")  # conservative pilot limit; not a provider limit
EXPIRATION = 600
LINKED_TEST = "LINKED_ACCOUNT_TEST"
LINKED_DESTINATION = "PEY_KEY_DEFAULT_TEST"


def _response(code, body):
    return {"statusCode": code, "headers": {"content-type": "application/json",
            "cache-control": "no-store", **default_cors_headers()},
            "body": json.dumps(body, ensure_ascii=False, separators=(",", ":"))}


def _now():
    return datetime.now(timezone.utc)


def _value(item, key):
    return item.get(key, {}).get("S", "")


def _normalize(text):
    return " ".join(text.casefold().split())


def _approved_account(secrets, owner):
    # Legacy operator-provisioned and self-service credentials share an owner-scoped path.
    secret_id = "mesa/personal/" + owner + "/pey"
    try:
        config = json.loads(secrets.get_secret_value(SecretId=secret_id)["SecretString"])
    except Exception:
        return None
    if not isinstance(config, dict):
        return None
    if config.get("personal_collections_approved") is not True and config.get("connection_authority") not in {"OWNER_DECLARED_PROVIDER_SCOPE", LINKED_TEST}:
        return None
    fields = ("api_key", "bank_account_id", "account_holder_name", "provider_approval_reference")
    if any(not isinstance(config.get(f), str) or not config[f].strip() for f in fields):
        return None
    if (config.get("connection_authority") == LINKED_TEST) != (config["bank_account_id"] == LINKED_DESTINATION):
        return None
    return config


def _record(item, *, include_qr=False):
    result = {key: _value(item, key) for key in (
        "request_id", "concept", "amount", "currency", "status", "created_at",
        "expires_at", "provider_returned_at", "last_checked_at", "qr_id", "last_readback_method")}
    try:
        result["receipts"] = json.loads(_value(item, "receipts_json") or "[]")
    except ValueError:
        result["receipts"] = []
        result["status"] = "RECORD_REVIEW_REQUIRED"
    linked = _value(item, "bank_account_id") == LINKED_DESTINATION
    result["record_type"] = LINKED_TEST if linked else "PERSONAL_COLLECTION"
    result["evidence_notice"] = ("Linked-account test: receiving-account ownership is not verified. " if linked else "") + "Provider read-back receipts are not signed-webhook verification or proof of a purchase."
    if include_qr and result["status"] == "QR_CREATED" and not result["receipts"]:
        try:
            active = datetime.fromisoformat(result["expires_at"]) > _now()
        except ValueError:
            active = False
        if active:
            result["qr_string"] = _value(item, "qr_string")
            result["qr_image_base64"] = _value(item, "qr_image_base64")
    return result


def _load(db, table, key):
    return db.get_item(TableName=table, Key=key, ConsistentRead=True).get("Item") or {}


def _change(db, table, key, fields, *, condition, values):
    names = {"#status": "status"}
    assignments = []
    for index, (name, value) in enumerate(fields.items()):
        alias = "#f" + str(index)
        token = ":v" + str(index)
        names[alias] = name
        values[token] = {"S": value}
        assignments.append(alias + " = " + token)
    db.update_item(TableName=table, Key=key, UpdateExpression="SET " + ", ".join(assignments),
                   ConditionExpression=condition, ExpressionAttributeNames=names,
                   ExpressionAttributeValues=values)


def reconcile_personal_record(dynamodb, table_name, key, item, config, pey):
    """Read only from Pey; persist a receipt only after exact QR matching."""
    if not item or not _value(item, "qr_id"):
        return _response(409, {"error": "no_confirmed_qr_to_reconcile"})
    if _value(item, "bank_account_id") != config["bank_account_id"]:
        return _response(409, {"error": "original_account_approval_required"})
    readback_method = "QR_ENDPOINT"
    qr_id = _value(item, "qr_id")
    try:
        txs, cursor = pey.list_qr_transactions(qr_id)
    except PeyApiError as exc:
        if exc.status_code in {401, 403, 429}:
            return _response(503, {"error": "pey_transaction_query_unavailable", "provider_http_status": exc.status_code,
                "detail": "Pey rejected or limited the read-only query. No payment state was changed."})
        try:
            txs, cursor = pey.list_api_key_qr_transactions(qr_id)
            readback_method = "API_KEY_EXACT_QR_FILTER"
        except PeyApiError as fallback:
            return _response(503, {"error": "pey_transaction_query_unavailable", "provider_http_status": fallback.status_code,
                "detail": "Neither Pey read-only transaction query completed. No payment state was changed."})
        except Exception:
            return _response(503, {"error": "pey_transaction_query_unavailable", "detail": "Alternate query failed; no payment state was changed."})
    except Exception:
        return _response(503, {"error": "pey_transaction_query_unavailable", "detail": "Read-only provider query failed; no payment state was changed."})
    if cursor and not txs:
        return _response(503, {"error": "pey_transaction_query_partial", "detail": "The available page is incomplete; absence of a payment cannot be asserted."})
    stage = "VALIDATE_RECEIPTS"
    try:
        receipts = json.loads(_value(item, "receipts_json") or "[]")
        seen = {r["transaction_id"]: r for r in receipts}
        discrepancies = False
        for tx in txs:
            if tx.status == "PENDING" and tx.currency == "MXN" and tx.payment_method == "CODI" and tx.payable_type == "API_CODI_QR" and tx.payable_id == _value(item, "qr_id"):
                continue
            if (tx.status != "PAID" or tx.currency != "MXN" or tx.payment_method != "CODI"
                    or tx.payable_type != "API_CODI_QR" or tx.payable_id != _value(item, "qr_id")
                    or not tx.transaction_id or tx.date_paid is None):
                discrepancies = True
                continue
            # Store only the non-sensitive financial evidence needed for this receipt.
            if not tx.amount.is_finite() or tx.amount <= 0 or tx.amount > Decimal("1000000000") or tx.amount != tx.amount.quantize(Decimal("0.01")):
                discrepancies = True
                continue
            receipt = {"transaction_id": tx.transaction_id, "amount": format(tx.amount, ".2f"),
                "currency": tx.currency, "date_paid": tx.date_paid,
                "source": "PEY_QR_TRANSACTION_READBACK"}
            if tx.transaction_id in seen and seen[tx.transaction_id] != receipt:
                discrepancies = True
                continue
            if tx.transaction_id not in seen and len(seen) >= 100:
                discrepancies = True
                continue
            seen[tx.transaction_id] = receipt
        receipts = list(seen.values())
        expected = Decimal(_value(item, "amount"))
        if any(Decimal(r["amount"]) != expected for r in receipts):
            discrepancies = True
        if cursor or len(receipts) > 1 or discrepancies or _value(item, "status") == "REVIEW_REQUIRED":
            status = "REVIEW_REQUIRED"
        elif receipts:
            status = "PAYMENT_OBSERVED"
        else:
            status = "QR_CREATED"
        # Optimistic concurrency prevents a stale read from dropping receipts.
        previous = _value(item, "last_checked_at")
        stage = "PERSIST_RECEIPTS"
        _change(dynamodb, table_name, key,
            {"status": status, "receipts_json": json.dumps(receipts, separators=(",", ":")),
             "last_checked_at": _now().isoformat(), "last_readback_method": readback_method},
            condition="attribute_exists(operation_id) AND #status = :old AND last_checked_at = :previous",
            values={":old": {"S": _value(item, "status")}, ":previous": {"S": previous}})
        stage = "READ_PERSISTED_RECEIPTS"
        persisted = _load(dynamodb, table_name, key)
        if not persisted:
            raise RuntimeError("No persisted record returned")
        return _response(200, {"request": _record(persisted, include_qr=True),
            "readback_coverage": "PARTIAL" if cursor else "CURRENT_PAGE_COMPLETE"})
    except Exception:
        return _response(503, {"error": "personal_reconciliation_not_completed", "stage": stage,
            "detail": "No new settlement is asserted by this response. Refresh the request before trying again. Stage: " + stage})



def reconcile_personal_webhook(payload, custom, *, dynamodb, table_name, secrets_client, pey_factory=PeyClient):
    """Called only after signature verification; resolve an existing exact QR and owner."""
    rid = custom.get("mesaPersonalRequestId")
    qr = payload.get("codiQrId")
    txid = payload.get("transactionId")
    if not isinstance(rid, str) or not re.fullmatch(r"[0-9a-fA-F-]{36}", rid) or not all(isinstance(v, str) and 0 < len(v) <= 200 for v in (qr, txid)):
        return _response(400, {"error": "invalid_personal_webhook_identity"})
    prefix = "PERSONAL_COLLECTION#"
    try:
        kwargs = {"TableName": table_name, "ConsistentRead": True,
                  "FilterExpression": "begins_with(operation_id, :p) AND record_key = :r AND qr_id = :q",
                  "ExpressionAttributeValues": {":p": {"S": prefix}, ":r": {"S": "REQUEST#" + rid}, ":q": {"S": qr}},
                  "ProjectionExpression": "operation_id, record_key"}
        matches = []
        for _ in range(100):
            page = dynamodb.scan(**kwargs)
            matches.extend(page.get("Items", []))
            if len(matches) > 1:
                return _response(503, {"error": "ambiguous_personal_webhook"})
            if not page.get("LastEvaluatedKey"):
                break
            kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]
        else:
            return _response(503, {"error": "personal_webhook_search_incomplete"})
        if len(matches) != 1:
            return _response(503, {"error": "personal_webhook_request_not_found"})
        partition = _value(matches[0], "operation_id")
        owner = partition.removeprefix(prefix)
        if not partition.startswith(prefix) or not re.fullmatch(r"[0-9a-f]{64}", owner):
            return _response(503, {"error": "invalid_personal_owner_scope"})
        key = {"operation_id": {"S": partition}, "record_key": {"S": "REQUEST#" + rid}}
        item = _load(dynamodb, table_name, key)
        config = _approved_account(secrets_client, owner)
        if not config or _value(item, "qr_id") != qr or _value(item, "request_id") != rid:
            return _response(503, {"error": "personal_webhook_scope_not_confirmed"})
        purpose = LINKED_TEST if _value(item, "bank_account_id") == LINKED_DESTINATION else "PERSONAL_COLLECTION"
        if custom.get("mesaPurpose") != purpose:
            return _response(503, {"error": "personal_webhook_purpose_mismatch"})
        result = reconcile_personal_record(dynamodb, table_name, key, item, config,
                                           pey_factory(api_key=config["api_key"], timeout_seconds=5))
        if result["statusCode"] != 200:
            return _response(503, {"error": "personal_webhook_readback_pending"})
        record = json.loads(result["body"])["request"]
        if not any(r.get("transaction_id") == txid for r in record.get("receipts", [])):
            return _response(503, {"error": "personal_webhook_transaction_not_observed"})
        classification = "PERSONAL_PAYMENT_OBSERVED" if record["status"] == "PAYMENT_OBSERVED" else "PERSONAL_REVIEW_REQUIRED"
        return _response(200, {"accepted": True, "classification": classification})
    except Exception:
        return _response(503, {"error": "personal_webhook_reconciliation_unavailable"})


def personal_payments_endpoint(event: Mapping[str, Any], *, dynamodb: Any, table_name: str,
                               secrets_client: Any, pey_factory=PeyClient):
    try:
        actor = actor_from_apigateway_event(event)
    except AuthenticationError:
        return _response(401, {"error": "authenticated_human_required"})
    owner = hashlib.sha256(actor.actor_id.encode()).hexdigest()
    partition = "PERSONAL_COLLECTION#" + owner
    method = event.get("httpMethod")
    route = event.get("resource") or event.get("path") or ""
    config = _approved_account(secrets_client, owner)
    linked = bool(config and config.get("connection_authority") == LINKED_TEST)

    if method == "POST" and route.endswith("/connect-account"):
        # Never accept another participant ID or a platform API key.
        if config:
            return _response(409, {"error": "personal_account_already_connected",
                "detail": "Use the existing account. Account replacement is not supported yet."})
        try:
            body = json.loads(event.get("body") or "{}")
            if not isinstance(body, dict) or set(body) - {"api_key", "account_holder_name", "bank_account_id", "clabe", "confirmed", "linked_account_test"} or body.get("confirmed") is not True:
                raise ValueError()
            api_key = body.get("api_key")
            name = body.get("account_holder_name")
            account_id = body.get("bank_account_id", "")
            clabe = body.get("clabe", "")
            if not isinstance(api_key, str) or not 8 <= len(api_key.strip()) <= 512 or any(c.isspace() for c in api_key.strip()):
                raise ValueError()
            if not isinstance(name, str) or not 2 <= len(name.strip()) <= 255 or any(ord(c) < 32 for c in name):
                raise ValueError()
            test_mode = body.get("linked_account_test", False)
            if not isinstance(test_mode, bool) or not isinstance(account_id, str) or not isinstance(clabe, str):
                raise ValueError()
            if sum((bool(account_id), bool(clabe), test_mode)) != 1:
                raise ValueError()
            if account_id and not re.fullmatch(r"[0-9A-HJKMNP-TV-Z]{26}", account_id.upper()):
                raise ValueError()
            if clabe and (not re.fullmatch(r"[0-9]{18}", clabe) or
                (10 - sum((int(n) * (3, 7, 1)[i % 3]) % 10 for i, n in enumerate(clabe[:17])) % 10) % 10 != int(clabe[-1])):
                raise ValueError()
            name, api_key = name.strip(), api_key.strip()
        except (ValueError, TypeError):
            return _response(400, {"error": "invalid_personal_account_fields"})
        # No bank credentials or full CLABE are persisted in the event table.
        provider = pey_factory(api_key=api_key, timeout_seconds=5)
        if test_mode:
            try:
                provider.verify_api_key_access()
            except Exception:
                return _response(409, {"error": "pey_key_access_not_confirmed"})
            account_id = LINKED_DESTINATION
            provider_status = "KEY_ACCESS_CONFIRMED"
        elif clabe:
            registration_key = {"operation_id": {"S": partition}, "record_key": {"S": "BANK_REGISTRATION_INTENT"}}
            try:
                dynamodb.put_item(TableName=table_name, Item={**registration_key,
                    "requested_at": {"S": _now().isoformat()}, "status": {"S": "REGISTRATION_RESERVED"}},
                    ConditionExpression="attribute_not_exists(operation_id) AND attribute_not_exists(record_key)")
            except Exception:
                return _response(409, {"error": "bank_registration_already_reserved",
                    "detail": "Check the prior registration in Pey. If it exists, connect it using its account ID; do not register again."})
            try:
                account_id, provider_status = provider.register_personal_bank_account(name=name, clabe=clabe)
                if not re.fullmatch(r"[0-9A-HJKMNP-TV-Z]{26}", account_id.upper()):
                    raise ValueError()
                _change(dynamodb, table_name, registration_key, {"status": "REGISTRATION_RETURNED", "bank_account_id": account_id},
                        condition="#status = :old", values={":old": {"S": "REGISTRATION_RESERVED"}})
            except Exception:
                return _response(503, {"error": "bank_registration_outcome_not_confirmed",
                    "detail": "Check Pey before retrying. If an account was created, use its ID to connect it."})
        else:
            account_id = account_id.upper()
            try:
                account = provider.get_bank_account(account_id)
                if (account.bank_account_id != account_id or account.entity.upper() != "PERSON"
                    or _normalize(account.account_holder_name) != _normalize(name)):
                    return _response(409, {"error": "personal_account_holder_or_scope_mismatch"})
                provider_status = account.codi_status
            except Exception:
                return _response(409, {"error": "pey_account_not_confirmed",
                    "detail": "Use the API-registered account ID for this same Pey key, not the CLABE or a portal payment-account ID."})
        if provider_status not in {"PENDING", "PROCESSING", "ACTIVE", "KEY_ACCESS_CONFIRMED"}:
            return _response(409, {"error": "pey_registration_not_ready", "bank_account_id": account_id})
        # This records the owner's declaration, not an independent Pey approval.
        secret = {"api_key": api_key, "account_holder_name": name, "bank_account_id": account_id,
            "connection_authority": LINKED_TEST if test_mode else "OWNER_DECLARED_PROVIDER_SCOPE",
            "provider_approval_reference": "KEY_ACCESS_OBSERVED_NOT_ACCOUNT_VERIFIED" if test_mode else "OWNER_DECLARATION_NOT_INDEPENDENT_APPROVAL",
            "connected_at": _now().isoformat()}
        try:
            secrets_client.create_secret(Name="mesa/personal/" + owner + "/pey",
                SecretString=json.dumps(secret, ensure_ascii=False))
        except Exception:
            return _response(503, {"error": "personal_account_save_not_confirmed",
                "detail": "Refresh account status. If no connection was saved, use the returned account ID to connect it.",
                "bank_account_id": account_id})
        return _response(201, {"account_status": "CONNECTION_RECORDED", "provider_status": provider_status,
            "bank_account_id": None if test_mode else account_id, "account_holder_name": None if test_mode else name,
            "connection_mode": LINKED_TEST if test_mode else "PERSONAL_COLLECTION", "verification_required": True})

    if method == "GET":
        try:
            page = dynamodb.query(TableName=table_name, ConsistentRead=True, Limit=50,
                KeyConditionExpression="operation_id = :owner AND begins_with(record_key, :prefix)",
                ExpressionAttributeValues={":owner": {"S": partition}, ":prefix": {"S": "REQUEST#"}})
            records = [_record(item, include_qr=bool(config and _value(item, "bank_account_id") == config["bank_account_id"])) for item in page.get("Items", [])]
            records.sort(key=lambda item: item["created_at"], reverse=True)
            access = _load(dynamodb, table_name, {"operation_id": {"S": partition}, "record_key": {"S": "ACCESS_REQUEST"}})
            registration = _load(dynamodb, table_name, {"operation_id": {"S": partition}, "record_key": {"S": "BANK_REGISTRATION_INTENT"}})
            return _response(200, {"account_status": "CONNECTION_RECORDED" if config else "CONNECTION_REQUIRED",
                "access_request": {"status": "REQUESTED", "requested_at": _value(access, "requested_at")} if access else None,
                "registration": {"status": _value(registration, "status"), "bank_account_id": _value(registration, "bank_account_id")} if registration else None,
                "requests": records, "coverage": "PARTIAL" if page.get("LastEvaluatedKey") else "COMPLETE",
                "connection_mode": LINKED_TEST if linked else "PERSONAL_COLLECTION",
                "account_holder_name": config["account_holder_name"] if config and not linked else None})
        except Exception:
            return _response(503, {"error": "personal_history_not_available"})

    if method == "POST" and route.endswith("/request-access"):
        try:
            body = json.loads(event.get("body") or "{}")
            if not isinstance(body, dict) or set(body) != {"confirmed"} or body["confirmed"] is not True:
                return _response(400, {"error": "personal_access_request_requires_confirmation"})
            access_key = {"operation_id": {"S": partition}, "record_key": {"S": "ACCESS_REQUEST"}}
            existing = _load(dynamodb, table_name, access_key)
            if existing:
                return _response(200, {"status": "REQUESTED", "requested_at": _value(existing, "requested_at")})
            requested_at = _now().isoformat()
            dynamodb.put_item(TableName=table_name, Item={**access_key,
                "actor_id": {"S": actor.actor_id}, "requested_at": {"S": requested_at},
                "status": {"S": "REQUESTED"}, "purpose": {"S": "OWN_ACCOUNT_PERSONAL_CODI_COLLECTION"}},
                ConditionExpression="attribute_not_exists(operation_id) AND attribute_not_exists(record_key)")
            return _response(201, {"status": "REQUESTED", "requested_at": requested_at})
        except Exception:
            return _response(503, {"error": "personal_access_request_not_confirmed"})

    if not config:
        return _response(403, {"error": "personal_account_connection_required",
            "detail": "Connect your own Pey credential and receiving account first."})
    pey = pey_factory(api_key=config["api_key"], timeout_seconds=5)
    if route.endswith("/verify-account"):
        try:
            if linked:
                pey.verify_api_key_access()
                return _response(200, {"account_status": "KEY_ACCESS_CONFIRMED", "provider_status": "KEY_ACCESS_CONFIRMED",
                    "connection_mode": LINKED_TEST, "ownership_scope_matches": None, "account_holder_name": None, "observed_at": _now().isoformat()})
            account = pey.get_bank_account(config["bank_account_id"])
            matches = (_normalize(account.account_holder_name) == _normalize(config["account_holder_name"])
                       and account.bank_account_id == config["bank_account_id"]
                       and account.entity.upper() == "PERSON")
            return _response(200, {"account_status": "ACTIVE" if matches and account.codi_status == "ACTIVE" else "NOT_READY",
                "provider_status": account.codi_status, "account_holder_name": account.account_holder_name if matches else None,
                "ownership_scope_matches": matches, "observed_at": _now().isoformat()})
        except Exception:
            return _response(503, {"error": "provider_account_not_verified"})

    try:
        body = json.loads(event.get("body") or "{}")
        if not isinstance(body, dict):
            raise ValueError()
        request_id = body.get("request_id")
        if not isinstance(request_id, str) or not re.fullmatch(r"[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}", request_id):
            raise ValueError()
    except (ValueError, TypeError):
        return _response(400, {"error": "invalid_personal_request"})
    key = {"operation_id": {"S": partition}, "record_key": {"S": "REQUEST#" + request_id}}
    try:
        item = _load(dynamodb, table_name, key)
    except Exception:
        return _response(503, {"error": "personal_record_not_available"})

    if route.endswith("/reconcile"):
        return reconcile_personal_record(dynamodb, table_name, key, item, config, pey)

    try:
        if set(body) != {"request_id", "amount", "concept", "confirmed"} or body["confirmed"] is not True:
            raise ValueError()
        amount_text = body["amount"]
        if not isinstance(amount_text, str) or not re.fullmatch(r"\d{1,5}(?:\.\d{1,2})?", amount_text):
            raise ValueError()
        amount = Decimal(amount_text)
        concept = body["concept"]
        if not isinstance(concept, str) or not concept.strip() or len(concept.strip()) > 40 or any(ord(c) < 32 for c in concept):
            raise ValueError()
        if not Decimal("0.01") <= amount <= MAX_AMOUNT or (linked and amount != Decimal("0.01")):
            raise ValueError()
        amount_text = format(amount, ".2f")
        concept = concept.strip()
    except (ValueError, KeyError, InvalidOperation):
        return _response(400, {"error": "invalid_amount_concept_or_consent"})
    if item:
        if _value(item, "amount") != amount_text or _value(item, "concept") != concept:
            return _response(409, {"error": "request_reference_already_used"})
        return _response(200, {"request": _record(item, include_qr=_value(item, "bank_account_id") == config["bank_account_id"]), "replayed": True})
    try:
        history = dynamodb.query(TableName=table_name, ConsistentRead=True, Limit=50,
            KeyConditionExpression="operation_id = :owner AND begins_with(record_key, :prefix)",
            ExpressionAttributeValues={":owner": {"S": partition}, ":prefix": {"S": "REQUEST#"}})
        if history.get("LastEvaluatedKey") or any(_value(row, "status") in {"CREATION_RESERVED", "CREATION_OUTCOME_UNKNOWN"} for row in history.get("Items", [])):
            return _response(409, {"error": "personal_history_review_required", "detail": "Review any uncertain creation or partial history before generating a new request."})
    except Exception:
        return _response(503, {"error": "personal_history_not_available"})
    try:
        if linked:
            pey.verify_api_key_access()
        else:
            account = pey.get_bank_account(config["bank_account_id"])
            if (account.codi_status != "ACTIVE" or account.entity.upper() != "PERSON"
                    or account.bank_account_id != config["bank_account_id"]
                    or _normalize(account.account_holder_name) != _normalize(config["account_holder_name"])):
                return _response(409, {"error": "personal_receiving_account_not_verified"})
    except Exception:
        return _response(503, {"error": "provider_account_not_verified"})
    created = _now()
    fields = {"request_id": request_id, "amount": amount_text, "concept": concept, "currency": "MXN",
              "status": "CREATION_RESERVED", "created_at": created.isoformat(), "bank_account_id": config["bank_account_id"],
              "expires_at": (created + timedelta(seconds=EXPIRATION)).isoformat(), "receipts_json": "[]",
              "last_checked_at": "", "provider_approval_reference": config["provider_approval_reference"]}
    try:
        dynamodb.put_item(TableName=table_name, Item={**key, **{k: {"S": v} for k, v in fields.items()}},
            ConditionExpression="attribute_not_exists(operation_id) AND attribute_not_exists(record_key)")
    except Exception:
        return _response(409, {"error": "request_reservation_not_confirmed",
            "detail": "Refresh existing requests. No provider creation was attempted by this call."})
    try:
        qr = pey.create_personal_qr(amount=amount, concept=concept, bank_account_id=None if linked else config["bank_account_id"],
            request_id=request_id, expiration_seconds=EXPIRATION)
        if len(qr.qr_string) > 16000 or len(qr.qr_id) > 200:
            raise ValueError("Provider returned oversized QR")
        _change(dynamodb, table_name, key,
            {"status": "QR_CREATED", "qr_id": qr.qr_id, "qr_string": qr.qr_string,
             "qr_image_base64": (qr.qr_image_base64 or "") if len(qr.qr_image_base64 or "") <= 120000 else "",
             "provider_returned_at": _now().isoformat()},
            condition="#status = :old", values={":old": {"S": "CREATION_RESERVED"}})
    except Exception:
        # A timeout or failed write may follow successful provider creation. Never retry POST.
        try:
            _change(dynamodb, table_name, key, {"status": "CREATION_OUTCOME_UNKNOWN"},
                condition="#status = :old", values={":old": {"S": "CREATION_RESERVED"}})
        except Exception:
            pass
        return _response(503, {"error": "qr_creation_outcome_unknown",
            "detail": "Do not create a replacement request until the original is checked in Pey."})
    return _response(201, {"request": _record(_load(dynamodb, table_name, key), include_qr=True)})
