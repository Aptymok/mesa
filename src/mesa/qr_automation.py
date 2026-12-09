"""Deterministic CoDi QR auto-issuance gate; payer authorization in bank app remains mandatory."""
from __future__ import annotations
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

def maybe_issue_authorized_qr(*, offer: dict[str, Any], buyer_authorization: dict[str, Any],
                              merchant_account: dict[str, Any], issue_qr: Any,
                              now: datetime | None = None) -> dict[str, Any]:
    instant = now or datetime.now(timezone.utc)
    def date(value: Any) -> datetime:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if parsed.tzinfo is None: raise ValueError("All authorization timestamps must include timezone.")
        return parsed.astimezone(timezone.utc)
    amount = Decimal(str(offer.get("amount", "NaN")))
    if not amount.is_finite() or amount <= 0: return {"issued": False, "reason": "INVALID_AMOUNT"}
    valid = (
        offer.get("status") == "CONFIRMED_BY_MERCHANT" and
        buyer_authorization.get("active") is True and
        merchant_account.get("authorized") is True and
        offer.get("operation_id") == buyer_authorization.get("operation_id") == merchant_account.get("operation_id") and
        offer.get("offer_id") == buyer_authorization.get("offer_id") and
        offer.get("merchant_id") == merchant_account.get("merchant_id") and
        Decimal(str(buyer_authorization.get("amount", "NaN"))) == amount and
        Decimal(str(merchant_account.get("amount", "NaN"))) == amount and
        offer.get("currency") == buyer_authorization.get("currency") == merchant_account.get("currency") and
        date(offer["expires_at"]) > instant and date(buyer_authorization["expires_at"]) > instant and
        date(merchant_account["expires_at"]) > instant
    )
    if not valid: return {"issued": False, "reason": "AUTHORITY_OR_TERMS_MISMATCH"}
    result = issue_qr()
    return {"issued": True, "result": result, "payer_bank_app_authorization_required": True}
