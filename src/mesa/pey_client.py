"""Small, explicit client for Pey's documented CoDi QR and transaction endpoints.

No credentials are embedded. POST /codi/qr is never retried automatically because
a timeout after provider acceptance could otherwise create an additional payable QR.
"""
from __future__ import annotations

import json
import hashlib
import os
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any, Mapping
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen


PEY_API_BASE = "https://api.pey.mx"


class PeyApiError(RuntimeError):
    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


@dataclass(frozen=True, slots=True)
class PeyQr:
    qr_id: str
    qr_string: str
    qr_image_base64: str | None = None


@dataclass(frozen=True, slots=True)
class PeyBankAccount:
    bank_account_id: str
    account_holder_name: str
    entity: str
    codi_status: str


@dataclass(frozen=True, slots=True)
class PeyTransaction:
    transaction_id: str
    status: str
    amount: Decimal
    currency: str
    payment_method: str
    payable_type: str
    payable_id: str
    date_paid: int | None
    raw: Mapping[str, Any]


class PeyClient:
    def __init__(
        self,
        api_key: str | None = None,
        *,
        base_url: str = PEY_API_BASE,
        timeout_seconds: float = 10.0,
    ) -> None:
        key = api_key or os.environ.get("PEY_API_KEY")
        if not key:
            raise ValueError("PEY_API_KEY is required; credentials must not be committed.")
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive.")
        self._api_key = key
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout_seconds

    def _request(self, method: str, path: str, body: Mapping[str, Any] | None = None, *, extra_headers: Mapping[str, str] | None = None) -> dict[str, Any]:
        data = None if body is None else json.dumps(
            body, separators=(",", ":"), ensure_ascii=False, allow_nan=False
        ).encode("utf-8")
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Accept": "application/json",
        }
        if data is not None:
            headers["Content-Type"] = "application/json"
        if extra_headers:
            headers.update(extra_headers)
        request = Request(
            f"{self._base_url}{path}",
            data=data,
            headers=headers,
            method=method,
        )
        try:
            with urlopen(request, timeout=self._timeout) as response:
                payload = response.read()
                decoded = json.loads(payload.decode("utf-8"))
        except HTTPError as exc:
            # Do not include response bodies: provider errors may echo sensitive input.
            raise PeyApiError(
                f"Pey API returned HTTP {exc.code}.", status_code=exc.code
            ) from exc
        except (URLError, TimeoutError, OSError) as exc:
            raise PeyApiError("Pey API request failed before a response was confirmed.") from exc
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise PeyApiError("Pey API returned an invalid JSON response.") from exc

        if not isinstance(decoded, dict):
            raise PeyApiError("Pey API response was not a JSON object.")
        return decoded

    def get_bank_account(self, bank_account_id: str) -> PeyBankAccount:
        if not bank_account_id.strip():
            raise ValueError("bank_account_id is required.")
        payload = self._request("GET", f"/bank-account/{quote(bank_account_id, safe='')}")
        try:
            result = PeyBankAccount(
                bank_account_id=str(payload["id"]),
                account_holder_name=str(payload["name"]),
                entity=str(payload["entity"]),
                codi_status=str(payload["codiStatus"]),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise PeyApiError("Pey bank-account response omitted required fields.") from exc
        if result.bank_account_id != bank_account_id:
            raise PeyApiError("Pey bank-account read-back returned a different account ID.")
        return result

    def create_qr(
        self,
        *,
        amount: Decimal,
        concept: str,
        bank_account_id: str,
        expected_account_holder_name: str,
        operation_id: str,
        authorization_id: str,
        offer_id: str,
        num_ref: str,
        expiration_seconds: int = 600,
        verified_bank_account: PeyBankAccount | None = None,
        idempotency_key: str | None = None,
    ) -> PeyQr:
        """Create a fixed-amount QR for one authorized merchant account.

        The caller must run the MESA authorization gate and durably record a
        creation intent before calling this method. This method performs one POST
        and never retries it automatically.
        """
        if amount <= Decimal("0"):
            raise ValueError("A CoDi QR for MESA must have a positive amount.")
        if not concept or len(concept) > 40:
            raise ValueError("Pey concept must contain 1 to 40 characters.")
        if not bank_account_id.strip():
            raise ValueError("A merchant-owned Pey bankAccountId is required.")
        if not expected_account_holder_name.strip():
            raise ValueError("The merchant's verified legal account-holder name is required.")
        account = verified_bank_account or self.get_bank_account(bank_account_id)
        if account.bank_account_id != bank_account_id:
            raise PeyApiError("Verified Pey bank-account ID does not match the requested destination.")
        normalize_name = lambda value: " ".join(value.casefold().split())
        if account.codi_status != "ACTIVE":
            raise PeyApiError("Merchant bank account is not ACTIVE for CoDi.")
        if normalize_name(account.account_holder_name) != normalize_name(expected_account_holder_name):
            raise PeyApiError("Pey bank-account holder does not match the verified merchant legal name.")
        if not operation_id or not authorization_id or not offer_id:
            raise ValueError("Operation, authorization, and offer references are required.")
        if not (1 <= len(num_ref) <= 7 and num_ref.isdigit()):
            raise ValueError("Pey numRef must contain 1 to 7 digits.")
        if expiration_seconds < 360:
            raise ValueError("Pey QR expiration must be at least 360 seconds.")

        payload = self._request(
            "POST",
            "/codi/qr",
            {
                "amount": float(amount),
                "concept": concept,
                "expiration": expiration_seconds,
                "generateImage": True,
                "numRef": num_ref,
                "bankAccountId": bank_account_id,
                "metadata": {
                    "mesaOperationId": operation_id,
                    "mesaAuthorizationId": authorization_id,
                    "mesaOfferId": offer_id,
                    "mesaIdempotencyKey": idempotency_key or "",
                },
            },
            extra_headers={"Idempotency-Key": idempotency_key} if idempotency_key else None,
        )
        qr_id = payload.get("id")
        qr_string = payload.get("qrString")
        if not isinstance(qr_id, str) or not qr_id or not isinstance(qr_string, str) or not qr_string:
            raise PeyApiError("Pey QR response omitted the required id or qrString.")
        qr_image = payload.get("qrImage")
        return PeyQr(
            qr_id=qr_id,
            qr_string=qr_string,
            qr_image_base64=qr_image if isinstance(qr_image, str) else None,
        )

    def register_personal_bank_account(self, *, name: str, clabe: str) -> tuple[str, str]:
        """Register the caller's own destination under their dedicated API key."""
        payload = self._request("POST", "/bank-account", {
            "alias": "MESA personal", "name": name, "clabe": clabe, "entity": "PERSON",
        })
        account_id, status = payload.get("id"), payload.get("codiStatus")
        if not isinstance(account_id, str) or not account_id or status not in {"PENDING", "PROCESSING", "ACTIVE", "ERROR"}:
            raise PeyApiError("Bank registration response not confirmed.")
        return account_id, status

    def verify_api_key_access(self) -> None:
        """Read-only access check; never assert receiving-account ownership or activation."""
        self._request("GET", "/transaction/api-key")

    def create_personal_qr(self, *, amount: Decimal, concept: str, bank_account_id: str | None,
                           request_id: str, expiration_seconds: int = 600) -> PeyQr:
        """One provider POST; caller reserves the approved personal request first."""
        if not amount.is_finite() or amount <= 0 or amount != amount.quantize(Decimal("0.01")):
            raise ValueError("Positive amount in MXN cents required.")
        if not concept or len(concept) > 40 or bank_account_id == "" or not request_id or expiration_seconds < 360:
            raise ValueError("A scoped receiving account, concept and request are required.")
        # Keep personal collection metadata distinct from the commercial webhook contract.
        num_ref = str(int.from_bytes(hashlib.sha256(request_id.encode()).digest()[:4], "big") % 10000000).zfill(7)
        if bank_account_id is None and amount != Decimal("0.01"):
            raise ValueError("Linked-account pilot is limited to one cent.")
        data = {
            "amount": float(amount), "concept": concept, "expiration": expiration_seconds,
            "generateImage": True, "numRef": num_ref,
            "metadata": {"mesaPersonalRequestId": request_id, "mesaPurpose": "LINKED_ACCOUNT_TEST" if bank_account_id is None else "PERSONAL_COLLECTION"},
        }
        if bank_account_id is not None:
            data["bankAccountId"] = bank_account_id
        payload = self._request("POST", "/codi/qr", data, extra_headers={"Idempotency-Key": request_id})
        qr_id, qr_string = payload.get("id"), payload.get("qrString")
        if not isinstance(qr_id, str) or not qr_id or not isinstance(qr_string, str) or not qr_string:
            raise PeyApiError("Pey QR response omitted required fields.")
        image = payload.get("qrImage")
        return PeyQr(qr_id, qr_string, image if isinstance(image, str) else None)

    @staticmethod
    def _parse_transaction(payload: Mapping[str, Any]) -> PeyTransaction:
        try:
            return PeyTransaction(
                transaction_id=str(payload["id"]),
                status=str(payload["status"]),
                amount=Decimal(str(payload["amount"])),
                currency=str(payload["currency"]),
                payment_method=str(payload["paymentMethod"]),
                payable_type=str(payload["payableType"]),
                payable_id=str(payload.get("payableId") or ""),
                date_paid=int(payload["datePaid"]) if payload.get("datePaid") is not None else None,
                raw=payload,
            )
        except (KeyError, TypeError, ValueError, InvalidOperation) as exc:
            raise PeyApiError("Pey transaction response omitted or invalidated required fields.") from exc

    def get_transaction(self, transaction_id: str) -> PeyTransaction:
        if not transaction_id.strip():
            raise ValueError("transaction_id is required.")
        payload = self._request("GET", f"/transaction/{quote(transaction_id, safe='')}")
        return self._parse_transaction(payload)

    def list_bank_account_transactions(
        self, bank_account_id: str, *, next_token: str | None = None,
    ) -> tuple[tuple[PeyTransaction, ...], str | None]:
        """Read one page (up to 80 items) of paid transactions for a registered bank account."""
        if not bank_account_id.strip():
            raise ValueError("bank_account_id is required.")
        query = {"nextToken": next_token} if next_token else {}
        suffix = "?" + urlencode(query) if query else ""
        payload = self._request("GET", f"/transaction/bank-account/{quote(bank_account_id, safe='')}{suffix}")
        items = payload.get("items")
        if not isinstance(items, list) or len(items) > 80:
            raise PeyApiError("Pey bank-account transaction response has an invalid items collection.")
        transactions = tuple(self._parse_transaction(item) for item in items if isinstance(item, dict))
        if len(transactions) != len(items):
            raise PeyApiError("Pey bank-account transaction response contains a malformed item.")
        token = payload.get("nextToken")
        if token is not None and not isinstance(token, str):
            raise PeyApiError("Pey bank-account transaction nextToken is invalid.")
        return transactions, token

    def list_api_key_qr_transactions(self, qr_id: str) -> tuple[tuple[PeyTransaction, ...], str | None]:
        """Alternate documented read-only path; return only the exact QR's records.
        
        A page token means coverage is incomplete. Never return unrelated transactions.
        """
        if not qr_id.strip():
            raise ValueError("qr_id is required.")
        payload = self._request("GET", "/transaction/api-key")
        items = payload.get("items")
        if not isinstance(items, list) or len(items) > 80 or any(not isinstance(item, dict) for item in items):
            raise PeyApiError("Pey API-key transaction response has an invalid items collection.")
        token = payload.get("nextToken")
        if token is not None and not isinstance(token, str):
            raise PeyApiError("Pey API-key transaction nextToken is invalid.")
        matched = tuple(self._parse_transaction(item) for item in items
                        if item.get("payableType") == "API_CODI_QR" and item.get("payableId") == qr_id)
        return matched, token

    def list_qr_transactions(
        self, qr_id: str, *, next_token: str | None = None,
    ) -> tuple[tuple[PeyTransaction, ...], str | None]:
        """Read one page (up to 20 items) of transactions for a QR created by this API key."""
        if not qr_id.strip():
            raise ValueError("qr_id is required.")
        query = {"nextToken": next_token} if next_token else {}
        suffix = "?" + urlencode(query) if query else ""
        payload = self._request("GET", f"/transaction/codi/qr/{quote(qr_id, safe='')}{suffix}")
        items = payload.get("items")
        if not isinstance(items, list) or len(items) > 20:
            raise PeyApiError("Pey QR transaction response has an invalid items collection.")
        # The QR-specific endpoint is scoped to this exact IDC by Pey.
        # Its documented items omit payableType and payableId. Bind only those
        # omitted fields to the authenticated request path, never override a
        # conflicting explicit identifier returned by the provider.
        transactions = tuple(self._parse_transaction({
            **item, "payableType": item.get("payableType", "API_CODI_QR"),
            "payableId": item.get("payableId", qr_id),
        }) for item in items if isinstance(item, dict))
        if len(transactions) != len(items):
            raise PeyApiError("Pey QR transaction response contains a malformed item.")
        token = payload.get("nextToken")
        if token is not None and not isinstance(token, str):
            raise PeyApiError("Pey QR transaction nextToken is invalid.")
        return transactions, token

    def iter_bank_account_transactions(
        self, bank_account_id: str, *, max_pages: int = 10,
    ):
        if not 1 <= max_pages <= 100:
            raise ValueError("max_pages must be between 1 and 100.")
        token = None
        for _ in range(max_pages):
            items, token = self.list_bank_account_transactions(bank_account_id, next_token=token)
            yield from items
            if not token:
                return

    def iter_qr_transactions(self, qr_id: str, *, max_pages: int = 10):
        if not 1 <= max_pages <= 100:
            raise ValueError("max_pages must be between 1 and 100.")
        token = None
        for _ in range(max_pages):
            items, token = self.list_qr_transactions(qr_id, next_token=token)
            yield from items
            if not token:
                return
