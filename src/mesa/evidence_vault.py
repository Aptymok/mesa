"""Private, immutable evidence-object storage with digest verification and access checks."""
from __future__ import annotations
import hashlib
import re
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import uuid4
from mesa.contracts import Actor
from mesa.reality_controls import add_months


class EvidenceVaultError(ValueError):
    pass


class EvidenceVault:
    def __init__(self, *, dynamodb: Any, object_store: Any, table_name: str,
                 bucket_name: str, retention_days: int = 365, max_bytes: int = 20_000_000):
        if retention_days < 183:
            raise ValueError("Evidence retention must cover at least six months.")
        self.dynamodb = dynamodb
        self.object_store = object_store
        self.table_name = table_name
        self.bucket_name = bucket_name
        self.retention_days = retention_days
        self.max_bytes = max_bytes

    def store(self, *, operation_id: str, actor: Actor, content: bytes,
              media_type: str, file_name: str, source_reference: str) -> dict[str, str]:
        if not operation_id or not isinstance(content, bytes) or not content or len(content) > self.max_bytes:
            raise EvidenceVaultError("Evidence content is empty or exceeds the configured size limit.")
        if not re.fullmatch(r"[A-Za-z0-9.+-]+/[A-Za-z0-9.+-]+", media_type):
            raise EvidenceVaultError("Evidence media type is invalid.")
        if not file_name.strip() or len(file_name) > 180 or not source_reference.strip():
            raise EvidenceVaultError("Evidence filename and source reference are required.")
        state = self.dynamodb.get_item(TableName=self.table_name, Key={
            "operation_id": {"S": operation_id}, "record_key": {"S": "STATE"},
        }, ConsistentRead=True).get("Item")
        if not state:
            raise EvidenceVaultError("Operation does not exist.")
        buyer_id = state.get("buyer_id", {}).get("S", "")
        merchant_id = state.get("merchant_id", {}).get("S", "")
        merchant_owner_id = state.get("merchant_owner_actor_id", {}).get("S", "")
        is_buyer = actor.has_role("buyer") and actor.actor_id == buyer_id
        is_merchant_owner = actor.has_role("merchant_owner") and actor.organization_id == merchant_id
        if not (is_buyer or is_merchant_owner or actor.has_role("evidence_admin")):
            raise EvidenceVaultError("Only an operation participant or evidence administrator may store evidence.")
        evidence_id = str(uuid4())
        digest = hashlib.sha256(content).hexdigest()
        created_at = datetime.now(timezone.utc)
        retain_until = created_at + timedelta(days=self.retention_days)
        minimum_six_months_until = add_months(created_at, 6)
        if retain_until < minimum_six_months_until:
            raise EvidenceVaultError("Configured evidence retention does not cover six calendar months.")
        object_key = f"operations/{operation_id}/evidence/{evidence_id}"
        try:
            result = self.object_store.put_object(
                Bucket=self.bucket_name, Key=object_key, Body=content, ContentType=media_type,
                Metadata={"sha256": digest, "operation-id": operation_id, "evidence-id": evidence_id},
            )
        except Exception as exc:
            raise EvidenceVaultError("Evidence object was not stored.") from exc
        version_id = result.get("VersionId", "")
        item = {
            "operation_id": {"S": operation_id}, "record_key": {"S": f"EVIDENCE#{evidence_id}"},
            "evidence_id": {"S": evidence_id}, "object_bucket": {"S": self.bucket_name},
            "object_key": {"S": object_key}, "object_version_id": {"S": version_id},
            "sha256": {"S": digest}, "byte_length": {"N": str(len(content))},
            "media_type": {"S": media_type}, "file_name": {"S": file_name},
            "source_reference": {"S": source_reference}, "uploaded_by": {"S": actor.actor_id},
            "retention_until": {"S": retain_until.isoformat()},
            "retention_minimum_until": {"S": minimum_six_months_until.isoformat()},
            "retention_policy": {"S": "MINIMUM_SIX_CALENDAR_MONTHS"},
            "created_at": {"S": created_at.isoformat()},
            "epistemic_status": {"S": "DECLARED"}, "integrity_status": {"S": "PENDING_READBACK"},
        }
        try:
            self.dynamodb.put_item(TableName=self.table_name, Item=item,
                ConditionExpression="attribute_not_exists(operation_id) AND attribute_not_exists(record_key)")
        except Exception as exc:
            raise EvidenceVaultError("Evidence object exists but its metadata was not durably recorded; reconciliation is required.") from exc
        return {"evidence_id": evidence_id, "sha256": digest, "byte_length": str(len(content)),
                "retention_until": retain_until.isoformat(), "epistemic_status": "DECLARED",
                "integrity_status": "PENDING_READBACK"}

    def retrieve(self, *, operation_id: str, evidence_id: str, actor: Actor) -> bytes:
        record = self.dynamodb.get_item(TableName=self.table_name, Key={
            "operation_id": {"S": operation_id}, "record_key": {"S": f"EVIDENCE#{evidence_id}"},
        }, ConsistentRead=True).get("Item")
        if not record:
            raise EvidenceVaultError("Evidence record was not found.")
        state = self.dynamodb.get_item(TableName=self.table_name, Key={
            "operation_id": {"S": operation_id}, "record_key": {"S": "STATE"},
        }, ConsistentRead=True).get("Item") or {}
        buyer_id = state.get("buyer_id", {}).get("S", "")
        merchant_id = state.get("merchant_id", {}).get("S", "")
        if not (actor.has_role("evidence_admin")
                or (actor.has_role("buyer") and actor.actor_id == buyer_id)
                or (actor.has_role("merchant_owner") and actor.organization_id == merchant_id)):
            raise EvidenceVaultError("This actor is not authorized to retrieve operation evidence.")
        args = {"Bucket": record["object_bucket"]["S"], "Key": record["object_key"]["S"]}
        version_id = record.get("object_version_id", {}).get("S")
        if version_id:
            args["VersionId"] = version_id
        try:
            response = self.object_store.get_object(**args)
            content = response["Body"].read()
        except Exception as exc:
            raise EvidenceVaultError("Evidence object could not be retrieved.") from exc
        actual = hashlib.sha256(content).hexdigest()
        if actual != record.get("sha256", {}).get("S"):
            raise EvidenceVaultError("Evidence integrity verification failed.")
        return content
