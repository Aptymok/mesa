"""Typed domain contracts. These records describe evidence; they do not grant authority."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from enum import StrEnum
from typing import Any
from uuid import uuid4


class EpistemicStatus(StrEnum):
    OBSERVED = "OBSERVED"
    DECLARED = "DECLARED"
    DERIVED = "DERIVED"
    INFERRED = "INFERRED"
    SIMULATED = "SIMULATED"
    NOT_OBSERVED = "NOT_OBSERVED"
    BLOCKED = "BLOCKED"


@dataclass(frozen=True, slots=True)
class Actor:
    actor_id: str
    role: str
    # Timestamp of the authenticated/verified session context (Cognito auth_time when used).
    # This is not legal identity verification or merchant KYC.
    verified_at: datetime
    contact_reference: str
    organization_id: str | None = None
    identity_provider: str | None = None
    roles: frozenset[str] = frozenset()

    def has_role(self, role: str) -> bool:
        return role == self.role or role in self.roles


@dataclass(frozen=True, slots=True)
class Offer:
    offer_id: str
    operation_id: str
    merchant_id: str
    amount: Decimal
    currency: str
    description: str
    source_reference: str
    observed_at: datetime
    expires_at: datetime


@dataclass(frozen=True, slots=True)
class PaymentAuthorization:
    authorization_id: str
    operation_id: str
    offer_id: str
    buyer_id: str
    merchant_id: str
    amount: Decimal
    currency: str
    purpose: str
    authorized_at: datetime
    expires_at: datetime
    revoked_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class OperationEvent:
    event_id: str = field(default_factory=lambda: str(uuid4()))
    operation_id: str = ""
    event_type: str = ""
    epistemic_status: EpistemicStatus = EpistemicStatus.DECLARED
    actor_id: str | None = None
    source_reference: str | None = None
    occurred_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    payload: dict[str, Any] = field(default_factory=dict)
    previous_event_hash: str | None = None
    event_hash: str | None = None


@dataclass(frozen=True, slots=True)
class PaymentObservation:
    transaction_id: str
    operation_id: str
    merchant_id: str
    amount: Decimal
    currency: str
    status: str
    payment_method: str
    observed_at: datetime
    epistemic_status: EpistemicStatus = EpistemicStatus.OBSERVED
