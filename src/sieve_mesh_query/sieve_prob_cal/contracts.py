"""Data contracts for probability calibration and Helmholtz free-energy OOD rejection."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


class CalibrationError(ValueError):
    """Raised on empty, non-finite, or invalid logit/temperature inputs."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"{code}: {message}")


@dataclass(frozen=True)
class CalibrationOutcome:
    """Calibrated candidate distribution with Decimal unity verification and OOD status."""

    logits: tuple[float, ...]
    temperature: float
    calibrated_probs: tuple[float, ...]
    decimal_probs: tuple[str, ...]
    decimal_sum: str
    unity_verified: bool
    logsumexp_value: float
    helmholtz_free_energy: float
    max_confidence: float
    is_ood: bool
    ood_reason: str | None
    domain_token_ratio: float
    diagnostics: tuple[str, ...] = field(default_factory=tuple)

    def as_dict(self) -> dict[str, Any]:
        return {
            "temperature": round(self.temperature, 6),
            "calibrated_probs": [round(p, 8) for p in self.calibrated_probs],
            "decimal_probs": list(self.decimal_probs),
            "decimal_sum": self.decimal_sum,
            "unity_verified": self.unity_verified,
            "logsumexp_value": round(self.logsumexp_value, 8),
            "helmholtz_free_energy": round(self.helmholtz_free_energy, 8),
            "max_confidence": round(self.max_confidence, 8),
            "is_ood": self.is_ood,
            "ood_reason": self.ood_reason,
            "domain_token_ratio": round(self.domain_token_ratio, 6),
            "diagnostics": list(self.diagnostics),
        }


@dataclass(frozen=True)
class TemperatureFitReport:
    """Before/after Expected Calibration Error (ECE) report for temperature scaling."""

    optimal_temperature: float
    ece_before: float
    ece_after: float
    nll_before: float
    nll_after: float
    sample_count: int

    def as_dict(self) -> dict[str, Any]:
        return {
            "optimal_temperature": round(self.optimal_temperature, 6),
            "ece_before": round(self.ece_before, 8),
            "ece_after": round(self.ece_after, 8),
            "nll_before": round(self.nll_before, 8),
            "nll_after": round(self.nll_after, 8),
            "sample_count": self.sample_count,
        }
