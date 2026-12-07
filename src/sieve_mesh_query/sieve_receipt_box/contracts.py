"""Data contracts for sieve rewrite tree and mismatch block receipt persistence."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


class ReceiptArchiveError(ValueError):
    """Raised on malformed receipt records or invalid archive queries."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"{code}: {message}")


@dataclass(frozen=True)
class SieveBlockReceipt:
    """Persistent audit receipt binding query outcome to active vocabulary config_hash."""

    receipt_id: str
    query_id: str
    raw_query: str
    config_hash: str
    vocab_version: int
    status: str
    block_codes: tuple[str, ...]
    rewrite_tree: dict[str, Any]
    calibration: dict[str, Any]
    created_at_utc: str
    policy_decision: dict[str, Any] | None = None
    evaluation_context: dict[str, Any] | None = None
    idempotency_key: str | None = None
    deduped: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "receipt_id": self.receipt_id,
            "query_id": self.query_id,
            "raw_query": self.raw_query,
            "config_hash": self.config_hash,
            "vocab_version": self.vocab_version,
            "status": self.status,
            "block_codes": list(self.block_codes),
            "rewrite_tree": self.rewrite_tree,
            "calibration": self.calibration,
            "created_at_utc": self.created_at_utc,
            "policy_decision": self.policy_decision,
            "evaluation_context": self.evaluation_context,
            "idempotency_key": self.idempotency_key,
            "deduped": self.deduped,
        }


@dataclass(frozen=True)
class ReceiptExportReport:
    """Result metadata of an atomic JSON export operation."""

    exported_count: int
    active_config_hash: str
    persisted: bool
    fallback_mode: str
    target_path: str
    error_code: str | None = None
    detail: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "exported_count": self.exported_count,
            "active_config_hash": self.active_config_hash,
            "persisted": self.persisted,
            "fallback_mode": self.fallback_mode,
            "target_path": self.target_path,
            "error_code": self.error_code,
            "detail": self.detail,
        }
