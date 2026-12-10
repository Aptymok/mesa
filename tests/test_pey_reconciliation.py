from decimal import Decimal
from mesa.pey_reconciliation import PeyPaymentReconciler, PeyReconciliationTarget
from mesa.pey_client import PeyTransaction


class DB:
    def __init__(self): self.items={}
    def get_item(self, **kw):
        key=(kw["Key"]["operation_id"]["S"],kw["Key"]["record_key"]["S"])
        return {"Item":self.items.get(key)}
    def put_item(self, **kw):
        item=kw["Item"];key=(item["operation_id"]["S"],item["record_key"]["S"])
        if key in self.items: raise RuntimeError("duplicate")
        self.items[key]=item


class Pey:
    def __init__(self): self.readbacks=0
    def iter_qr_transactions(self, qr_id, max_pages=10):
        yield PeyTransaction("tx-1","PAID",Decimal("125.00"),"MXN","CODI","API_CODI_QR",qr_id,1,
            {"metadata":{"mesaOperationId":"op-1"}})
    def get_transaction(self, transaction_id):
        self.readbacks+=1
        return PeyTransaction(transaction_id,"PAID",Decimal("125.00"),"MXN","CODI","API_CODI_QR","qr-1",1,
            {"metadata":{"mesaOperationId":"op-1"}})


def test_pey_reconciliation_requires_individual_readback_and_persists_payment():
    db,pey,events=DB(),Pey(),[]
    service=PeyPaymentReconciler(dynamodb=db,table_name="mesa",
        client_loader=lambda merchant:pey,append_event=lambda **event:events.append(event))
    result=service.reconcile(targets=[PeyReconciliationTarget(
        "op-1","merchant-1","qr-1","125.00","MXN")])
    assert result["accepted_transaction_ids"]==["tx-1"]
    assert pey.readbacks==1
    assert db.items[("op-1","PAYMENT#TX#tx-1")]["classification"]["S"]=="ACCEPTED"
    assert events[0]["event_type"]=="PEY_PAYMENT_RECOVERED_BY_RECONCILIATION"



def test_bank_account_reconciliation_matches_persisted_operation_metadata_and_readback():
    db, events = DB(), []
    class BankPey(Pey):
        def iter_bank_account_transactions(self, account_id, max_pages=10):
            yield PeyTransaction("tx-bank", "PAID", Decimal("125.00"), "MXN", "CODI",
                "BANK_TRANSFER", "", 1, {"metadata": {"mesaOperationId": "op-1"}})
        def get_transaction(self, transaction_id):
            self.readbacks += 1
            return PeyTransaction(transaction_id, "PAID", Decimal("125.00"), "MXN",
                "CODI", "BANK_TRANSFER", "", 1,
                {"metadata": {"mesaOperationId": "op-1"}})
    pey = BankPey()
    service = PeyPaymentReconciler(dynamodb=db, table_name="mesa",
        client_loader=lambda merchant: pey, append_event=lambda **event: events.append(event))
    result = service.reconcile(targets=[PeyReconciliationTarget(
        "op-1", "merchant-1", None, "125.00", "MXN", bank_account_id="bank-1")])
    assert result["accepted_transaction_ids"] == ["tx-bank"]
    assert pey.readbacks == 1



def test_reconciliation_records_distinct_second_payment_as_overpayment():
    db, pey, events = DB(), Pey(), []
    service = PeyPaymentReconciler(
        dynamodb=db, table_name="mesa", client_loader=lambda merchant: pey,
        append_event=lambda **event: events.append(event),
        payment_recorder=lambda target, observed: "OVERPAYMENT_RECORDED",
    )
    result = service.reconcile(targets=[PeyReconciliationTarget(
        "op-1", "merchant-1", "qr-1", "125.00", "MXN")])
    assert result["accepted_transaction_ids"] == ["tx-1"]
    assert events[0]["event_type"] == "PEY_ADDITIONAL_PAYMENT_CLASSIFIED_AS_OVERPAYMENT"
