import pytest

from mesa.pey_client import PeyApiError, PeyClient


def tx(identifier):
    return {
        "id": identifier, "status": "PAID", "amount": 125,
        "currency": "MXN", "paymentMethod": "CODI",
        "payableType": "API_CODI_QR", "payableId": "qr-1",
        "datePaid": 1796493600,
    }


def client_with(responses):
    client = PeyClient("secret")
    calls = []
    def request(method, path, body=None, *, extra_headers=None):
        calls.append((method, path))
        return responses.pop(0)
    client._request = request
    return client, calls


def test_bank_account_transaction_pagination_uses_documented_path_and_next_token():
    client, calls = client_with([
        {"items": [tx("tx-1")], "nextToken": "cursor / one"},
        {"items": [tx("tx-2")], "nextToken": None},
    ])
    items = list(client.iter_bank_account_transactions("bank-1", max_pages=2))
    assert [item.transaction_id for item in items] == ["tx-1", "tx-2"]
    assert calls == [
        ("GET", "/transaction/bank-account/bank-1"),
        ("GET", "/transaction/bank-account/bank-1?nextToken=cursor+%2F+one"),
    ]


def test_qr_transaction_page_uses_documented_path_and_caps_items():
    client, calls = client_with([{"items": [tx("tx-1")], "nextToken": None}])
    items, token = client.list_qr_transactions("qr-1")
    assert items[0].transaction_id == "tx-1"
    assert token is None
    assert calls == [("GET", "/transaction/codi/qr/qr-1")]


def test_rejects_malformed_transaction_page_and_unbounded_page_count():
    client, _ = client_with([{"items": "not-an-array", "nextToken": None}])
    with pytest.raises(PeyApiError, match="items"):
        client.list_qr_transactions("qr-1")
    with pytest.raises(ValueError, match="max_pages"):
        list(client.iter_qr_transactions("qr-1", max_pages=101))
