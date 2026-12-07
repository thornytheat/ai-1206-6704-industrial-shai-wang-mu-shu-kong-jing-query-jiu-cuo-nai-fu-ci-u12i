"""Data contracts for chemical resistance priority arbitration and UTC window validation."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

CATEGORY_PRIORITY: dict[str, int] = {
    "acid_ban": 400,
    "chloride_limit": 300,
    "temp_window": 200,
    "default": 100,
}


class CorrosionPolicyError(ValueError):
    """Raised on malformed policy timestamps, intervals, or exposure queries."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"{code}: {message}")


@dataclass(frozen=True)
class PolicyRule:
    """Normalized chemical resistance rule with strict UTC half-open [start, end) window."""

    rule_id: str
    category: str
    priority: int
    medium: str
    blocked_alloys: tuple[str, ...]
    action: str
    reason: str
    window_start_utc: datetime
    window_end_utc: datetime
    max_temp_c: float | None = None
    chloride_ppm_max: float | None = None
    max_ph: float | None = None


@dataclass(frozen=True)
class AlloyExposureRequest:
    """Operating chemical environment evaluated against active resistance policies."""

    alloy: str
    medium: str
    eval_timestamp_utc: str
    temp_c: float = 25.0
    chloride_ppm: float = 0.0
    ph: float = 7.0


@dataclass(frozen=True)
class PolicyDecision:
    """Deterministic arbitration verdict with matched rules and overlap diagnostics."""

    alloy: str
    medium: str
    eval_timestamp_utc: str
    allowed: bool
    action: str
    winning_rule_id: str
    winning_category: str
    winning_priority: int
    reason: str
    config_hash: str
    cache_hit: bool
    matched_rule_ids: tuple[str, ...] = field(default_factory=tuple)
    overlap_conflicts: tuple[str, ...] = field(default_factory=tuple)

    def as_dict(self) -> dict[str, Any]:
        return {
            "alloy": self.alloy,
            "medium": self.medium,
            "eval_timestamp_utc": self.eval_timestamp_utc,
            "allowed": self.allowed,
            "action": self.action,
            "winning_rule_id": self.winning_rule_id,
            "winning_category": self.winning_category,
            "winning_priority": self.winning_priority,
            "reason": self.reason,
            "config_hash": self.config_hash,
            "cache_hit": self.cache_hit,
            "matched_rule_ids": list(self.matched_rule_ids),
            "overlap_conflicts": list(self.overlap_conflicts),
        }
