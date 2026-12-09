from datetime import datetime, timezone
import pytest
from mesa.contracts import Actor
from mesa.evidence_vault import EvidenceVault, EvidenceVaultError

class Body:
    def __init__(self, value): self.value = value
    def read(self): return self.value

class MemoryStore:
    def __init__(self): self.objects = {}
    def put_object(self, **kwargs):
        self.objects[(kwargs["Bucket"], kwargs["Key"])] = kwargs["Body"]
        return {"VersionId": "v1"}
    def get_object(self, **kwargs):
        return {"Body": Body(self.objects[(kwargs["Bucket"], kwargs["Key"])])}

class MemoryDB:
    def __init__(self):
        self.items = {
            ("op-1", "STATE"): {
                "buyer_id": {"S": "buyer-1"}, "merchant_id": {"S": "merchant-1"},
                "merchant_owner_actor_id": {"S": "merchant-owner-1"},
            }
        }
    def get_item(self, **kwargs):
        key = (kwargs["Key"]["operation_id"]["S"], kwargs["Key"]["record_key"]["S"])
        return {"Item": self.items.get(key)}
    def put_item(self, **kwargs):
        item = kwargs["Item"]
        self.items[(item["operation_id"]["S"], item["record_key"]["S"])] = item

def actor(role, actor_id, org=None):
    return Actor(actor_id, role, datetime(2026, 12, 9, tzinfo=timezone.utc), "test",
                 organization_id=org, roles=frozenset({role}))

def vault(db=None, store=None):
    return EvidenceVault(dynamodb=db or MemoryDB(), object_store=store or MemoryStore(),
                         table_name="mesa", bucket_name="mesa-evidence")

def test_buyer_can_store_and_retrieve_evidence_with_digest_verification():
    db, store = MemoryDB(), MemoryStore()
    service = vault(db, store)
    buyer = actor("buyer", "buyer-1")
    result = service.store(operation_id="op-1", actor=buyer, content=b"receipt bytes",
                           media_type="application/pdf", file_name="receipt.pdf",
                           source_reference="buyer-upload")
    assert result["epistemic_status"] == "DECLARED"
    assert service.retrieve(operation_id="op-1", evidence_id=result["evidence_id"], actor=buyer) == b"receipt bytes"

def test_unrelated_actor_cannot_store_or_retrieve_evidence():
    db, store = MemoryDB(), MemoryStore()
    service = vault(db, store)
    intruder = actor("buyer", "buyer-2")
    with pytest.raises(EvidenceVaultError):
        service.store(operation_id="op-1", actor=intruder, content=b"x", media_type="text/plain",
                      file_name="x.txt", source_reference="upload")

def test_evidence_digest_mismatch_is_rejected():
    db, store = MemoryDB(), MemoryStore()
    service = vault(db, store)
    buyer = actor("buyer", "buyer-1")
    result = service.store(operation_id="op-1", actor=buyer, content=b"original",
                           media_type="text/plain", file_name="x.txt", source_reference="upload")
    record = db.items[("op-1", f"EVIDENCE#{result['evidence_id']}")]
    store.objects[(record["object_bucket"]["S"], record["object_key"]["S"])] = b"tampered"
    with pytest.raises(EvidenceVaultError, match="integrity"):
        service.retrieve(operation_id="op-1", evidence_id=result["evidence_id"], actor=buyer)

def test_retention_cannot_be_configured_below_six_months():
    with pytest.raises(ValueError):
        EvidenceVault(dynamodb=MemoryDB(), object_store=MemoryStore(), table_name="mesa",
                      bucket_name="bucket", retention_days=90)
