import hashlib
import json
from decimal import Decimal
from types import SimpleNamespace

from mesa.personal_payments import personal_payments_endpoint
from mesa.pey_client import PeyBankAccount, PeyQr, PeyTransaction

RID = "12345678-1234-1234-1234-123456789abc"
RID2 = "12345678-1234-1234-1234-123456789abd"


def event(method="POST", route="/personal-payments", body=None, actor="buyer-1"):
    return {"httpMethod": method, "resource": route, "body": json.dumps(body or {}),
            "requestContext": {"authorizer": {"claims": {"sub": actor, "email": "verified@example.test",
                "email_verified": "true", "auth_time": "1796493600", "cognito:groups": ["buyers"]}}}}


class DB:
    def __init__(self):
        self.rows = {}
    def _key(self, values):
        return (values["operation_id"]["S"], values["record_key"]["S"])
    def get_item(self, **kwargs):
        return {"Item": self.rows.get(self._key(kwargs["Key"]), {}).copy()}
    def put_item(self, **kwargs):
        item = kwargs["Item"]
        key = self._key(item)
        if key in self.rows:
            raise RuntimeError("Conditional conflict")
        self.rows[key] = item.copy()
    def query(self, **kwargs):
        owner = kwargs["ExpressionAttributeValues"][":owner"]["S"]
        return {"Items": [v.copy() for (p, k), v in self.rows.items()
                           if p == owner and k.startswith("REQUEST#")]}
    def update_item(self, **kwargs):
        row = self.rows[self._key(kwargs["Key"])]
        names = kwargs["ExpressionAttributeNames"]
        values = kwargs["ExpressionAttributeValues"]
        if row["status"] != values[":old"]:
            raise RuntimeError("Conditional conflict")
        if ":previous" in values and row["last_checked_at"] != values[":previous"]:
            raise RuntimeError("Conditional conflict")
        for part in kwargs["UpdateExpression"].removeprefix("SET ").split(", "):
            alias, token = part.split(" = ")
            row[names[alias]] = values[token]


class Provider:
    def __init__(self, *, fail=False, entity="PERSON"):
        self.calls = 0
        self.fail = fail
        self.entity = entity
        self.transactions = []
    def get_bank_account(self, account_id):
        return PeyBankAccount(account_id, "Example Owner", self.entity, "ACTIVE")
    def create_personal_qr(self, **kwargs):
        self.calls += 1
        assert kwargs["bank_account_id"] == "own-account"
        if self.fail:
            raise TimeoutError()
        return PeyQr("qr-1", "provider-payload", None)
    def list_qr_transactions(self, qr_id):
        assert qr_id == "qr-1"
        return tuple(self.transactions), None


def invoke(db, provider, ev, *, approved=True):
    allowed = "mesa/personal/" + hashlib.sha256(b"buyer-1").hexdigest() + "/pey"
    def secret(SecretId):
        if not approved or SecretId != allowed:
            raise KeyError()
        return {"SecretString": json.dumps({"personal_collections_approved": True, "api_key": "private",
            "account_holder_name": "Example Owner", "bank_account_id": "own-account",
            "provider_approval_reference": "approved-example"})}
    return personal_payments_endpoint(ev, dynamodb=db, table_name="mesa",
        secrets_client=SimpleNamespace(get_secret_value=secret), pey_factory=lambda **kwargs: provider)


def request(rid=RID):
    return {"request_id": rid, "amount": "1.00", "concept": "Own transfer", "confirmed": True}


def body(response):
    return json.loads(response["body"])


def test_activation_is_not_provider_approval_and_no_global_key_fallback():
    db, provider = DB(), Provider()
    result = invoke(db, provider, event(route="/personal-payments/request-access", body={"confirmed": True}), approved=False)
    assert result["statusCode"] == 201
    result = invoke(db, provider, event("GET"), approved=False)
    assert body(result)["account_status"] == "CONNECTION_REQUIRED"
    assert body(result)["access_request"]["status"] == "REQUESTED"
    assert invoke(db, provider, event(body=request()), approved=False)["statusCode"] == 403
    assert provider.calls == 0


def test_personal_qr_replays_without_duplicate_creation_and_is_owner_private():
    db, provider = DB(), Provider()
    result = invoke(db, provider, event(body=request()))
    assert result["statusCode"] == 201
    assert body(result)["request"]["status"] == "QR_CREATED"
    assert body(result)["request"]["receipts"] == []
    result = invoke(db, provider, event(body=request()))
    assert body(result)["replayed"] is True
    assert provider.calls == 1
    result = invoke(db, provider, event("GET", actor="other-user"))
    assert body(result)["requests"] == []
    result = invoke(db, provider, event("GET"), approved=False)
    assert "qr_string" not in body(result)["requests"][0]


def test_unknown_creation_blocks_new_request_without_second_provider_post():
    db, provider = DB(), Provider(fail=True)
    assert invoke(db, provider, event(body=request()))["statusCode"] == 503
    assert body(invoke(db, provider, event("GET")))["requests"][0]["status"] == "CREATION_OUTCOME_UNKNOWN"
    assert invoke(db, provider, event(body=request(RID2)))["statusCode"] == 409
    assert provider.calls == 1


def test_account_scope_and_exact_user_consent_are_mandatory():
    db, provider = DB(), Provider(entity="BUSINESS")
    assert invoke(db, provider, event(body=request()))["statusCode"] == 409
    assert invoke(db, provider, event(body={**request(), "bank_account_id": "other"}))["statusCode"] == 400
    assert invoke(db, provider, event(body={**request(), "confirmed": False}))["statusCode"] == 400
    assert provider.calls == 0


def transaction(txid, amount="1.00", qr="qr-1"):
    return PeyTransaction(txid, "PAID", Decimal(amount), "MXN", "CODI", "API_CODI_QR", qr, 1797000000, {})


def test_reconciliation_preserves_receipts_and_flags_duplicates():
    db, provider = DB(), Provider()
    invoke(db, provider, event(body=request()))
    read = event(route="/personal-payments/reconcile", body={"request_id": RID})
    assert body(invoke(db, provider, read))["request"]["status"] == "QR_CREATED"
    provider.transactions = [transaction("tx-1")]
    result = body(invoke(db, provider, read))["request"]
    assert result["status"] == "PAYMENT_OBSERVED"
    assert len(result["receipts"]) == 1
    assert "qr_string" not in result
    provider.transactions = [transaction("tx-1"), transaction("tx-2")]
    result = body(invoke(db, provider, read))["request"]
    assert result["status"] == "REVIEW_REQUIRED"
    assert len(result["receipts"]) == 2
    provider.transactions = [transaction("wrong", qr="other")]
    result = body(invoke(db, provider, read))["request"]
    assert result["status"] == "REVIEW_REQUIRED"
    assert len(result["receipts"]) == 2


def test_reconciliation_flags_wrong_amount():
    db, provider = DB(), Provider()
    invoke(db, provider, event(body=request()))
    provider.transactions = [transaction("tx-1", "2")]
    result = body(invoke(db, provider, event(route="/personal-payments/reconcile", body={"request_id": RID})))["request"]
    assert result["status"] == "REVIEW_REQUIRED"
    assert result["receipts"][0]["amount"] == "2.00"


def test_self_service_links_only_matching_account_with_own_credentials():
    db = DB()
    account_id = "01JBAVWE4NS5TGXHWGMX3KH23Q"
    saved = {}
    class Vault:
        def get_secret_value(self, **kwargs):
            if not saved:
                raise KeyError()
            return {"SecretString": saved["SecretString"]}
        def create_secret(self, **kwargs):
            assert kwargs["Name"] == "mesa/personal/" + hashlib.sha256(b"buyer-1").hexdigest() + "/pey"
            saved.update(kwargs)
    provider = Provider()
    data = {"api_key": "personal-key-example", "account_holder_name": "Example Owner", "bank_account_id": account_id, "confirmed": True}
    ev = event(route="/personal-payments/connect-account", body=data)
    result = personal_payments_endpoint(ev, dynamodb=db, table_name="mesa", secrets_client=Vault(),
                                       pey_factory=lambda **kwargs: provider)
    assert result["statusCode"] == 201
    assert body(result)["account_status"] == "CONNECTION_RECORDED"
    assert "api_key" not in body(result)
    assert json.loads(saved["SecretString"])["connection_authority"] == "OWNER_DECLARED_PROVIDER_SCOPE"
    assert provider.calls == 0


def test_self_service_registration_returns_pending_and_never_repeats_registration():
    db = DB()
    account_id = "01JBAVWE4NS5TGXHWGMX3KH23Q"
    saved = {}
    class Vault:
        def get_secret_value(self, **kwargs):
            raise KeyError()
        def create_secret(self, **kwargs):
            raise RuntimeError("Save failed")
    calls = []
    provider = Provider()
    def register(**kwargs):
        calls.append(kwargs)
        return account_id, "PENDING"
    provider.register_personal_bank_account = register
    # Synthetic checksum-valid CLABE for unit test only.
    digits = "12345678901234567"
    check = (10 - sum((int(n)*(3,7,1)[i%3])%10 for i,n in enumerate(digits))%10)%10
    ev = event(route="/personal-payments/connect-account", body={"api_key": "personal-key-example",
        "account_holder_name": "Example Owner", "clabe": digits+str(check), "confirmed": True})
    def call():
        return personal_payments_endpoint(ev, dynamodb=db, table_name="mesa", secrets_client=Vault(),
                                          pey_factory=lambda **kwargs: provider)
    first = call()
    assert first["statusCode"] == 503
    assert body(first)["bank_account_id"] == account_id
    assert call()["statusCode"] == 409
    assert len(calls) == 1
    assert all("clabe" not in row for row in db.rows.values())


def test_linked_account_test_needs_no_bank_id_and_is_limited_to_one_cent():
    db = DB()
    saved = {}
    calls = []
    class Vault:
        def get_secret_value(self, SecretId):
            if SecretId not in saved:
                raise KeyError()
            return {"SecretString": saved[SecretId]}
        def create_secret(self, Name, SecretString):
            saved[Name] = SecretString
    provider = Provider()
    provider.verify_api_key_access = lambda: None
    def no_lookup(*args):
        raise AssertionError("No account ID available")
    provider.get_bank_account = no_lookup
    def create(**kwargs):
        assert kwargs["bank_account_id"] is None
        assert kwargs["amount"] == Decimal("0.01")
        calls.append(kwargs)
        return PeyQr("qr-1", "provider-payload", None)
    provider.create_personal_qr = create
    def call(ev):
        return personal_payments_endpoint(ev, dynamodb=db, table_name="mesa",
            secrets_client=Vault(), pey_factory=lambda **kwargs: provider)
    payload = {"api_key":"test-key-example","account_holder_name":"Test account",
               "linked_account_test":True,"confirmed":True}
    route = "/personal-payments/connect-account"
    assert call(event(route=route, body={**payload,"bank_account_id":"01JBAVWE4NS5TGXHWGMX3KH23Q"}))["statusCode"] == 400
    connected = call(event(route=route, body=payload))
    assert connected["statusCode"] == 201
    assert body(connected)["bank_account_id"] is None
    assert body(connected)["account_holder_name"] is None
    check = body(call(event(route="/personal-payments/verify-account")))
    assert check["account_status"] == "KEY_ACCESS_CONFIRMED"
    assert check["ownership_scope_matches"] is None
    assert call(event(body=request()))["statusCode"] == 400
    tiny = {**request(),"amount":"0.01"}
    created = call(event(body=tiny))
    assert created["statusCode"] == 201
    assert body(created)["request"]["record_type"] == "LINKED_ACCOUNT_TEST"
    assert body(created)["request"]["receipts"] == []
    assert call(event(body=tiny))["statusCode"] == 200
    assert len(calls) == 1
    assert body(call(event("GET", actor="other-user")))["requests"] == []
    provider.transactions = [transaction("tx-1", "0.01")]
    result = body(call(event(route="/personal-payments/reconcile",body={"request_id":RID})))["request"]
    assert result["status"] == "PAYMENT_OBSERVED"
    assert result["record_type"] == "LINKED_ACCOUNT_TEST"


def test_reconciliation_recovers_from_qr_endpoint_failure_without_creating_payment():
    from mesa.pey_client import PeyApiError
    db, provider = DB(), Provider()
    invoke(db, provider, event(body=request()))
    def unavailable(qr_id):
        raise PeyApiError("provider unavailable", status_code=500)
    provider.list_qr_transactions = unavailable
    def alternate(qr_id):
        assert qr_id == "qr-1"
        return (transaction("tx-1"),), None
    provider.list_api_key_qr_transactions = alternate
    ev = event(route="/personal-payments/reconcile", body={"request_id": RID})
    result = invoke(db, provider, ev)
    assert result["statusCode"] == 200
    assert body(result)["request"]["status"] == "PAYMENT_OBSERVED"
    assert body(result)["request"]["last_readback_method"] == "API_KEY_EXACT_QR_FILTER"
    assert provider.calls == 1


def test_reconciliation_does_not_bypass_rate_limit_or_assert_payment():
    from mesa.pey_client import PeyApiError
    db, provider = DB(), Provider()
    invoke(db, provider, event(body=request()))
    def limited(qr_id):
        raise PeyApiError("limit", status_code=429)
    provider.list_qr_transactions = limited
    result = invoke(db, provider, event(route="/personal-payments/reconcile", body={"request_id": RID}))
    assert result["statusCode"] == 503
    assert body(result)["provider_http_status"] == 429
    assert body(invoke(db, provider, event("GET")))["requests"][0]["receipts"] == []
    assert provider.calls == 1


def test_api_key_readback_filters_unrelated_transactions_before_parsing():
    from mesa.pey_client import PeyClient
    client = PeyClient(api_key="synthetic-test-key")
    def read(method, path):
        assert method == "GET" and path == "/transaction/api-key"
        return {"items": [
            {"id":"tx-1", "status":"PAID", "amount":0.01, "currency":"MXN",
             "paymentMethod":"CODI", "payableType":"API_CODI_QR", "payableId":"qr-1", "datePaid":1797000000},
            {"payableId":"unrelated", "payableType":"API_CODI_QR"},
        ], "nextToken":None}
    client._request = read
    txs, cursor = client.list_api_key_qr_transactions("qr-1")
    assert len(txs) == 1 and txs[0].transaction_id == "tx-1" and cursor is None


def test_documented_qr_scoped_readback_missing_payable_fields(monkeypatch):
    from mesa.pey_client import PeyClient
    client = PeyClient(api_key="synthetic-test-key")
    monkeypatch.setattr(client, "_request", lambda method, path: {"items": [
        {"id":"tx-1","status":"PAID","amount":0.01,"currency":"MXN","paymentMethod":"CODI","datePaid":1797000000},
        {"id":"tx-other","status":"PAID","amount":0.01,"currency":"MXN","paymentMethod":"CODI","datePaid":1797000000,"payableId":"other"}
    ]})
    txs, cursor = client.list_qr_transactions("qr-1")
    assert txs[0].payable_id == "qr-1"
    assert txs[0].payable_type == "API_CODI_QR"
    assert txs[1].payable_id == "other"


def test_personal_webhook_reconciles_existing_request_without_creating_payment():
    from mesa.personal_payments import reconcile_personal_webhook
    db, provider = DB(), Provider()
    invoke(db, provider, event(body=request()))
    provider.transactions = [transaction("tx-1")]
    def scan(**kwargs):
        vals = kwargs["ExpressionAttributeValues"]
        return {"Items":[v.copy() for (p,k),v in db.rows.items() if p.startswith(vals[":p"]["S"]) and k == vals[":r"]["S"] and v.get("qr_id") == vals[":q"]]}
    db.scan = scan
    allowed = "mesa/personal/" + hashlib.sha256(b"buyer-1").hexdigest() + "/pey"
    def secret(SecretId):
        assert SecretId == allowed
        return {"SecretString":json.dumps({"personal_collections_approved":True,"api_key":"private","account_holder_name":"Example Owner","bank_account_id":"own-account","provider_approval_reference":"approved-example"})}
    def check(qr):
        return reconcile_personal_webhook({"codiQrId":qr,"transactionId":"tx-1"},{"mesaPersonalRequestId":RID,"mesaPurpose":"PERSONAL_COLLECTION"},dynamodb=db,table_name="mesa",secrets_client=SimpleNamespace(get_secret_value=secret),pey_factory=lambda **kw: provider)
    assert check("wrong")["statusCode"] == 503
    assert body(check("qr-1"))["classification"] == "PERSONAL_PAYMENT_OBSERVED"
    assert body(check("qr-1"))["classification"] == "PERSONAL_PAYMENT_OBSERVED"
    assert len(body(invoke(db,provider,event("GET")))["requests"][0]["receipts"]) == 1
    assert provider.calls == 1
