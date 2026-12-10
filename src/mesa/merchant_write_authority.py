"""Persisted per-merchant write consent and effective-scope gate.

The verifier callback must perform a fresh provider-side scope/credential check;
declared scopes alone never grant write authority.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Callable, Mapping


class MerchantWriteAuthorityError(RuntimeError):
    pass


class MerchantWriteAuthority:
    def __init__(self, *, dynamodb: Any, table_name: str,
                 provider_scope_verifier: Callable[[str, Mapping[str, Any]], Mapping[str, Any]],
                 append_event: Callable[..., Any]):
        self.db = dynamodb
        self.table = table_name
        self.verify_provider = provider_scope_verifier
        self.append_event = append_event

    @staticmethod
    def _key(merchant_id: str, provider: str) -> dict[str, Any]:
        return {"operation_id": {"S": "MERCHANT#" + merchant_id},
                "record_key": {"S": "WRITE_CONSENT#" + provider}}

    def record_consent(self, *, merchant_id: str, owner_actor_id: str, provider: str,
                       consent_id: str, confirmed: bool, credential_reference: str,
                       declared_scopes: tuple[str, ...], token_mode: str,
                       expires_at: datetime) -> dict[str, Any]:
        provider = provider.lower()
        if provider not in {"shopify", "woocommerce"} or confirmed is not True:
            raise MerchantWriteAuthorityError("Explicit merchant-owner write consent is required.")
        if not all((merchant_id, owner_actor_id, consent_id, credential_reference)):
            raise MerchantWriteAuthorityError("Merchant, owner, consent and credential references are required.")
        if expires_at.tzinfo is None or expires_at <= datetime.now(timezone.utc):
            raise MerchantWriteAuthorityError("Consent expiry must be a future timezone-aware timestamp.")
        required = "write_orders" if provider == "shopify" else "write"
        if required not in declared_scopes:
            raise MerchantWriteAuthorityError("Required provider write scope was not declared.")
        if provider == "shopify" and token_mode != "offline":
            raise MerchantWriteAuthorityError("Shopify order creation requires an offline access token.")
        verified = self.verify_provider(provider, {
            "credential_reference": credential_reference,
            "declared_scopes": list(declared_scopes),
            "token_mode": token_mode,
            "merchant_id": merchant_id,
        })
        effective = tuple(sorted(set(verified.get("effective_scopes", []))))
        if verified.get("credential_valid") is not True or required not in effective:
            raise MerchantWriteAuthorityError("Provider credential or effective write scope could not be verified.")
        now = datetime.now(timezone.utc)
        item = {
            **self._key(merchant_id, provider),
            "merchant_id": {"S": merchant_id}, "owner_actor_id": {"S": owner_actor_id},
            "provider": {"S": provider}, "consent_id": {"S": consent_id},
            "credential_reference": {"S": credential_reference},
            "declared_scopes_json": {"S": __import__("json").dumps(sorted(set(declared_scopes)))},
            "verified_scopes_json": {"S": __import__("json").dumps(list(effective))},
            "token_mode": {"S": token_mode}, "credential_valid": {"BOOL": True},
            "consent_active": {"BOOL": True}, "consent_confirmed_at": {"S": now.isoformat()},
            "expires_at": {"S": expires_at.astimezone(timezone.utc).isoformat()},
            "scope_verified_at": {"S": now.isoformat()},
            "verification_source": {"S": str(verified.get("source_reference", "provider:scope-readback"))},
        }
        self.db.put_item(TableName=self.table, Item=item)
        self.append_event(event_type="MERCHANT_WRITE_CONSENT_AUTHORIZED",
            actor_id=owner_actor_id, payload={
                "merchant_id": merchant_id, "provider": provider, "consent_id": consent_id,
                "effective_scopes": list(effective), "token_mode": token_mode,
                "credential_valid": True, "write_execution": "AUTHORIZED",
                "verified_at": now.isoformat(),
            })
        return {"merchant_id": merchant_id, "provider": provider,
                "write_execution": "AUTHORIZED", "effective_scopes": list(effective),
                "expires_at": item["expires_at"]["S"]}

    def revoke_consent(self, *, merchant_id: str, owner_actor_id: str,
                       provider: str, consent_id: str, revocation_id: str) -> None:
        provider = provider.lower()
        item = self.db.get_item(TableName=self.table, Key=self._key(merchant_id, provider),
                                ConsistentRead=True).get("Item")
        if (not item or item.get("owner_actor_id", {}).get("S") != owner_actor_id
                or item.get("consent_id", {}).get("S") != consent_id):
            raise MerchantWriteAuthorityError("Active merchant write consent was not found for this owner.")
        self.db.put_item(TableName=self.table, Item={
            "operation_id": {"S": "MERCHANT#" + merchant_id},
            "record_key": {"S": "WRITE_CONSENT_REVOCATION#" + provider},
            "merchant_id": {"S": merchant_id}, "provider": {"S": provider},
            "consent_id": {"S": consent_id}, "revocation_id": {"S": revocation_id},
            "owner_actor_id": {"S": owner_actor_id},
            "revoked_at": {"S": datetime.now(timezone.utc).isoformat()},
            "epistemic_status": {"S": "DECLARED"},
        }, ConditionExpression="attribute_not_exists(operation_id) AND attribute_not_exists(record_key)")
        self.append_event(event_type="MERCHANT_WRITE_CONSENT_REVOKED",
            actor_id=owner_actor_id, payload={"merchant_id": merchant_id,
            "provider": provider, "consent_id": consent_id,
            "write_execution": "NOT_AUTHORIZED", "revocation_id": revocation_id})

    def resolve(self, *, merchant_id: str, provider: str) -> dict[str, Any]:
        provider = provider.lower()
        item = self.db.get_item(TableName=self.table, Key=self._key(merchant_id, provider),
                                ConsistentRead=True).get("Item")
        revocation = self.db.get_item(TableName=self.table, Key={
            "operation_id": {"S": "MERCHANT#" + merchant_id},
            "record_key": {"S": "WRITE_CONSENT_REVOCATION#" + provider},
        }, ConsistentRead=True).get("Item")
        reasons = []
        if not item:
            reasons.append("MERCHANT_WRITE_CONSENT_MISSING")
        else:
            if revocation and revocation.get("consent_id", {}).get("S") == item.get("consent_id", {}).get("S"):
                reasons.append("MERCHANT_WRITE_CONSENT_REVOKED")
            if item.get("consent_active", {}).get("BOOL") is not True:
                reasons.append("MERCHANT_WRITE_CONSENT_REVOKED")
            if item.get("credential_valid", {}).get("BOOL") is not True:
                reasons.append("PROVIDER_CREDENTIAL_NOT_VERIFIED")
            expires = item.get("expires_at", {}).get("S", "")
            try:
                if datetime.fromisoformat(expires) <= datetime.now(timezone.utc):
                    reasons.append("MERCHANT_WRITE_CONSENT_EXPIRED")
            except ValueError:
                reasons.append("MERCHANT_WRITE_CONSENT_EXPIRY_INVALID")
            try:
                scopes = __import__("json").loads(item.get("verified_scopes_json", {}).get("S", "[]"))
            except (TypeError, ValueError):
                scopes = []
                reasons.append("EFFECTIVE_SCOPE_RECORD_INVALID")
            required = "write_orders" if provider.lower() == "shopify" else "write" if provider.lower() == "woocommerce" else ""
            if not required or required not in scopes:
                reasons.append("EFFECTIVE_WRITE_SCOPE_MISSING")
            if provider.lower() == "shopify" and item.get("token_mode", {}).get("S") != "offline":
                reasons.append("SHOPIFY_OFFLINE_TOKEN_REQUIRED")
            if not reasons:
                fresh = self.verify_provider(provider.lower(), {
                    "credential_reference": item.get("credential_reference", {}).get("S", ""),
                    "declared_scopes": __import__("json").loads(item.get("declared_scopes_json", {}).get("S", "[]")),
                    "token_mode": item.get("token_mode", {}).get("S", ""),
                    "merchant_id": merchant_id,
                })
                current_scopes = set(fresh.get("effective_scopes", []))
                if fresh.get("credential_valid") is not True:
                    reasons.append("PROVIDER_CREDENTIAL_NOT_VALID")
                if required not in current_scopes:
                    reasons.append("EFFECTIVE_WRITE_SCOPE_REVOKED")
                scopes = sorted(current_scopes)
        authorized = not reasons
        if not authorized:
            self.append_event(event_type="MERCHANT_WRITE_AUTHORITY_BLOCKED",
                actor_id=item.get("owner_actor_id", {}).get("S", "system") if item else "system",
                payload={"merchant_id": merchant_id, "provider": provider.lower(),
                         "write_execution": "NOT_AUTHORIZED", "reasons": reasons})
        return {
            "merchant_consent_active": authorized,
            "write_execution_authorized": authorized,
            "verified_scopes": scopes if item else [],
            "provider": provider.lower(),
            "token_mode": item.get("token_mode", {}).get("S", "") if item else "",
            "credential_valid": item.get("credential_valid", {}).get("BOOL") is True if item else False,
            "reasons": reasons,
            "write_execution": "AUTHORIZED" if authorized else "NOT_AUTHORIZED",
        }
