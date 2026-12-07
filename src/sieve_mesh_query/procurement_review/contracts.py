"""Contracts for procurement usability adjudication and withdrawal-impact review."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


class ProcurementReviewError(ValueError):
    """Raised on invalid procurement adjudication or review requests."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"{code}: {message}")


# Effective procurement marks shown alongside every receipt in the receipt query.
STATE_PURCHASE_READY = "PURCHASE_READY"
STATE_BLOCKED_NOT_PURCHASABLE = "BLOCKED_NOT_PURCHASABLE"
STATE_SUSPENDED_WITHDRAWN_BASIS = "SUSPENDED_WITHDRAWN_BASIS"
STATE_REVIEW_REQUIRED = "REVIEW_REQUIRED"
STATE_REVIEW_CLEARED = "REVIEW_CLEARED"
STATE_REVIEW_UPHELD = "REVIEW_UPHELD"

# States that authorize the corrected screen result for procurement.
PROCUREMENT_USABLE_STATES: frozenset[str] = frozenset(
    {STATE_PURCHASE_READY, STATE_REVIEW_CLEARED}
)

# Stable machine-readable reason codes.
REASON_READY = "PROCUREMENT_READY"
REASON_ORIGINAL_BLOCK = "ORIGINAL_OUTCOME_BLOCKED"
REASON_WITHDRAWN_BASIS = "CORROSION_USAGE_WITHDRAWN"
REASON_BASIS_STILL_VALID = "CORROSION_BASIS_STILL_ALLOWED"
REASON_WINDOW_OVERLAP = "WINDOW_OVERLAP_CONFLICT_REVIEW"
REASON_EVIDENCE_INCOMPLETE = "EVIDENCE_INCOMPLETE"
REASON_MANUAL_CLEARED = "MANUAL_REVIEW_CLEARED"
REASON_MANUAL_UPHELD = "MANUAL_REVIEW_UPHELD"

REVIEW_DECISIONS = ("CLEAR", "UPHOLD", "RECHECK")


def procurement_usable(state: str) -> bool:
    return state in PROCUREMENT_USABLE_STATES


@dataclass(frozen=True)
class ProcurementVerdict:
    """System-adjudicated procurement usability of one archived correction receipt."""

    receipt_id: str
    procurement_state: str
    usable_for_procurement: bool
    reason_codes: tuple[str, ...]
    origin_vocab_version: int | None = None
    origin_config_hash: str | None = None
    adjudicated_vocab_version: int | None = None
    adjudicated_config_hash: str | None = None
    origin_policy: dict[str, Any] | None = None
    adjudicated_policy: dict[str, Any] | None = None
    withdrawal_changes: tuple[dict[str, Any], ...] = field(default_factory=tuple)
    source: str = "IMPACT_SCAN"
    review_id: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "receipt_id": self.receipt_id,
            "procurement_state": self.procurement_state,
            "usable_for_procurement": self.usable_for_procurement,
            # Convenience aliases for callers using different procurement naming.
            "procurement_eligible": self.usable_for_procurement,
            "procurement_allowed": self.usable_for_procurement,
            "purchase_eligible": self.usable_for_procurement,
            "can_purchase": self.usable_for_procurement,
            "reason_codes": list(self.reason_codes),
            "reasons": list(self.reason_codes),
            "origin_vocab_version": self.origin_vocab_version,
            "origin_config_hash": self.origin_config_hash,
            "adjudicated_vocab_version": self.adjudicated_vocab_version,
            "adjudicated_config_hash": self.adjudicated_config_hash,
            "origin_policy": self.origin_policy,
            "adjudicated_policy": self.adjudicated_policy,
            "withdrawal_changes": list(self.withdrawal_changes),
            "source": self.source,
            "review_id": self.review_id,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ProcurementVerdict":
        return cls(
            receipt_id=str(data["receipt_id"]),
            procurement_state=str(data["procurement_state"]),
            usable_for_procurement=bool(data["usable_for_procurement"]),
            reason_codes=tuple(data.get("reason_codes", ())),
            origin_vocab_version=data.get("origin_vocab_version"),
            origin_config_hash=data.get("origin_config_hash"),
            adjudicated_vocab_version=data.get("adjudicated_vocab_version"),
            adjudicated_config_hash=data.get("adjudicated_config_hash"),
            origin_policy=data.get("origin_policy"),
            adjudicated_policy=data.get("adjudicated_policy"),
            withdrawal_changes=tuple(data.get("withdrawal_changes", ())),
            source=str(data.get("source", "IMPACT_SCAN")),
            review_id=data.get("review_id"),
        )


@dataclass(frozen=True)
class WithdrawalImpactReport:
    """Deterministic per-receipt scope adjudication after a corrosion-usage withdrawal."""

    scan_id: str
    scanned_at_utc: str
    candidate_version: int
    candidate_config_hash: str
    parent_version: int | None
    total_receipts: int
    adjudicated_count: int
    affected_count: int
    purchase_ready_count: int
    blocked_count: int
    review_required_count: int
    review_protected_count: int
    affected_receipt_ids: tuple[str, ...]
    withdrawal_changes: tuple[dict[str, Any], ...]
    verdicts: tuple[ProcurementVerdict, ...]

    def as_dict(self) -> dict[str, Any]:
        return {
            "scan_id": self.scan_id,
            "scanned_at_utc": self.scanned_at_utc,
            "candidate_version": self.candidate_version,
            "candidate_config_hash": self.candidate_config_hash,
            "parent_version": self.parent_version,
            "total_receipts": self.total_receipts,
            "adjudicated_count": self.adjudicated_count,
            "affected_count": self.affected_count,
            "purchase_ready_count": self.purchase_ready_count,
            "blocked_count": self.blocked_count,
            "review_required_count": self.review_required_count,
            "review_protected_count": self.review_protected_count,
            "affected_receipt_ids": list(self.affected_receipt_ids),
            "withdrawal_changes": list(self.withdrawal_changes),
            "verdicts": [v.as_dict() for v in self.verdicts],
        }


@dataclass(frozen=True)
class ProcurementReviewRecord:
    """Idempotent review decision bound to one receipt; retries never archive receipts."""

    review_id: str
    idempotency_key: str
    receipt_id: str
    decision: str
    reviewer: str
    note: str
    replayed: bool
    attempt_no: int
    verdict: dict[str, Any]
    created_at_utc: str
    updated_at_utc: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "review_id": self.review_id,
            "idempotency_key": self.idempotency_key,
            "receipt_id": self.receipt_id,
            "decision": self.decision,
            "reviewer": self.reviewer,
            "note": self.note,
            "replayed": self.replayed,
            "attempt_no": self.attempt_no,
            "verdict": self.verdict,
            "created_at_utc": self.created_at_utc,
            "updated_at_utc": self.updated_at_utc,
        }
