"""Public facade for shifted LogSumExp probability calibration and OOD rejection."""

from __future__ import annotations

import json
from pathlib import Path

from sieve_mesh_query.sieve_prob_cal.contracts import (
    CalibrationOutcome,
    TemperatureFitReport,
)
from sieve_mesh_query.sieve_prob_cal.energy_calibrator import (
    compute_ece_and_nll,
    fit_temperature_nll,
    helmholtz_free_energy,
    quantize_probs_decimal_unity,
    shifted_logsumexp,
    stable_softmax,
    validate_logits,
)


class SieveProbCalService:
    """Calibrates rewrite candidate logits and rejects out-of-domain queries."""

    def __init__(
        self,
        standards_path: Path | None = None,
        temperature: float = 1.35,
        ood_energy_threshold: float = -2.45,
        min_domain_token_ratio: float = 0.25,
    ) -> None:
        self.temperature = temperature
        self.ood_energy_threshold = ood_energy_threshold
        self.min_domain_token_ratio = min_domain_token_ratio
        if standards_path is not None and standards_path.is_file():
            data = json.loads(standards_path.read_text(encoding="utf-8"))
            cal = data.get("calibration") or {}
            self.temperature = float(cal.get("temperature", self.temperature))
            self.ood_energy_threshold = float(cal.get("ood_energy_threshold", self.ood_energy_threshold))
            self.min_domain_token_ratio = float(cal.get("min_domain_token_ratio", self.min_domain_token_ratio))

    def calibrate(
        self,
        candidate_logits: list[float] | tuple[float, ...],
        domain_token_ratio: float = 1.0,
        temperature_override: float | None = None,
    ) -> CalibrationOutcome:
        logits = validate_logits(candidate_logits)
        temp = self.temperature if temperature_override is None else float(temperature_override)
        probs = stable_softmax(logits, temperature=temp)
        dec_probs, dec_sum, unity_ok = quantize_probs_decimal_unity(probs)
        lse = shifted_logsumexp(tuple(z / temp for z in logits))
        free_energy = helmholtz_free_energy(logits, temperature=temp)
        max_conf = max(probs)

        ood_reasons: list[str] = []
        if domain_token_ratio < self.min_domain_token_ratio:
            ood_reasons.append(
                f"LOW_DOMAIN_COVERAGE:{domain_token_ratio:.2f}<{self.min_domain_token_ratio:.2f}"
            )
        if free_energy > self.ood_energy_threshold:
            ood_reasons.append(
                f"HIGH_FREE_ENERGY:{free_energy:.4f}>{self.ood_energy_threshold:.4f}"
            )

        is_ood = bool(ood_reasons)
        diagnostics = [f"LSE:{lse:.6f}", f"ENERGY:{free_energy:.6f}", f"UNITY:{dec_sum}"]
        if is_ood:
            diagnostics.append("OOD_REJECTED")

        return CalibrationOutcome(
            logits=logits,
            temperature=temp,
            calibrated_probs=probs,
            decimal_probs=dec_probs,
            decimal_sum=dec_sum,
            unity_verified=unity_ok,
            logsumexp_value=lse,
            helmholtz_free_energy=free_energy,
            max_confidence=max_conf,
            is_ood=is_ood,
            ood_reason=";".join(ood_reasons) if ood_reasons else None,
            domain_token_ratio=domain_token_ratio,
            diagnostics=tuple(diagnostics),
        )

    def fit_temperature(
        self,
        logits_batch: list[tuple[float, ...]],
        labels: list[int],
    ) -> TemperatureFitReport:
        validated = [validate_logits(row) for row in logits_batch]
        ece_before, nll_before = compute_ece_and_nll(validated, labels, temperature=1.0)
        opt_t = fit_temperature_nll(validated, labels)
        ece_after, nll_after = compute_ece_and_nll(validated, labels, temperature=opt_t)
        return TemperatureFitReport(
            optimal_temperature=opt_t,
            ece_before=ece_before,
            ece_after=ece_after,
            nll_before=nll_before,
            nll_after=nll_after,
            sample_count=len(validated),
        )
