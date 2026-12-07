"""Numerically stable shifted LogSumExp, Decimal quantization, ECE, and free-energy OOD."""

from __future__ import annotations

import math
from decimal import Decimal, ROUND_HALF_EVEN

from sieve_mesh_query.sieve_prob_cal.contracts import CalibrationError

PROB_QUANT = Decimal("0.000001")
UNITY_DECIMAL = Decimal("1.000000")
INT_SCALE = 1_000_000


def validate_logits(logits: list[float] | tuple[float, ...]) -> tuple[float, ...]:
    """Validate non-empty finite float logits."""
    if not logits:
        raise CalibrationError("EMPTY_LOGITS", "candidate_logits cannot be empty")
    cleaned: list[float] = []
    for idx, val in enumerate(logits):
        fval = float(val)
        if not math.isfinite(fval):
            raise CalibrationError("NON_FINITE_LOGIT", f"Logit at index {idx} is not finite: {val}")
        cleaned.append(fval)
    return tuple(cleaned)


def shifted_logsumexp(values: tuple[float, ...]) -> float:
    """Compute log(sum(exp(x))) via max-shift to prevent overflow/underflow."""
    peak = max(values)
    shifted_sum = math.fsum(math.exp(x - peak) for x in values)
    return peak + math.log(shifted_sum)


def stable_softmax(logits: tuple[float, ...], temperature: float = 1.0) -> tuple[float, ...]:
    """Compute temperature-scaled softmax using shifted exponentiation."""
    if not math.isfinite(temperature) or temperature <= 0.0:
        raise CalibrationError("INVALID_TEMPERATURE", f"temperature must be positive finite, got {temperature}")
    scaled = tuple(z / temperature for z in logits)
    peak = max(scaled)
    exps = [math.exp(v - peak) for v in scaled]
    denom = math.fsum(exps)
    if denom <= 0.0 or not math.isfinite(denom):
        raise CalibrationError("SOFTMAX_DEGENERATE", "Softmax denominator collapsed")
    return tuple(val / denom for val in exps)


def quantize_probs_decimal_unity(probs: tuple[float, ...]) -> tuple[tuple[str, ...], str, bool]:
    """Quantize float probabilities to 6 decimals conserving exact sum == 1.000000."""
    raw_units = [p * INT_SCALE for p in probs]
    floors = [int(math.floor(u)) for u in raw_units]
    deficit = INT_SCALE - sum(floors)
    remainders = sorted(
        [(raw_units[i] - floors[i], -i, i) for i in range(len(probs))],
        reverse=True,
    )
    for step in range(max(0, deficit)):
        _, _, idx = remainders[step]
        floors[idx] += 1
    while sum(floors) > INT_SCALE:
        max_idx = max(range(len(floors)), key=lambda idx: floors[idx])
        floors[max_idx] -= 1

    decimals = [
        (Decimal(count) / Decimal(INT_SCALE)).quantize(PROB_QUANT, rounding=ROUND_HALF_EVEN)
        for count in floors
    ]
    total = sum(decimals, Decimal("0.000000"))
    return (
        tuple(str(d) for d in decimals),
        str(total),
        total == UNITY_DECIMAL,
    )


def helmholtz_free_energy(logits: tuple[float, ...], temperature: float = 1.0) -> float:
    """Compute E(x) = -T * LogSumExp(logits / T); higher (less negative) implies OOD."""
    scaled = tuple(z / temperature for z in logits)
    return -temperature * shifted_logsumexp(scaled)


def compute_ece_and_nll(
    logits_batch: list[tuple[float, ...]],
    labels: list[int],
    temperature: float = 1.0,
    num_bins: int = 10,
) -> tuple[float, float]:
    """Compute Expected Calibration Error (ECE) and negative log-likelihood (NLL)."""
    if not logits_batch or len(logits_batch) != len(labels):
        raise CalibrationError("BATCH_LABEL_MISMATCH", "logits_batch and labels must have equal non-zero length")
    n = len(logits_batch)
    bins: list[list[tuple[float, float]]] = [[] for _ in range(num_bins)]
    total_nll = 0.0

    for logits, target in zip(logits_batch, labels):
        probs = stable_softmax(logits, temperature=temperature)
        if target < 0 or target >= len(probs):
            raise CalibrationError("LABEL_OUT_OF_RANGE", f"Label {target} invalid for {len(probs)} classes")
        pred_cls = max(range(len(probs)), key=lambda idx: probs[idx])
        conf = probs[pred_cls]
        acc = 1.0 if pred_cls == target else 0.0
        total_nll -= math.log(max(probs[target], 1e-12))
        bin_idx = min(num_bins - 1, int(conf * num_bins))
        bins[bin_idx].append((conf, acc))

    ece = 0.0
    for bucket in bins:
        if not bucket:
            continue
        avg_conf = sum(c for c, _ in bucket) / len(bucket)
        avg_acc = sum(a for _, a in bucket) / len(bucket)
        ece += (len(bucket) / n) * abs(avg_acc - avg_conf)
    return ece, total_nll / n


def fit_temperature_nll(
    logits_batch: list[tuple[float, ...]],
    labels: list[int],
) -> float:
    """Find optimal scalar temperature T > 0 minimizing validation NLL via two-stage search."""
    best_t = 1.0
    _, best_nll = compute_ece_and_nll(logits_batch, labels, temperature=1.0)
    # Coarse grid up to T=10.0 followed by local refinement.
    for step in range(1, 98):
        cand = 0.25 + step * 0.1
        _, nll = compute_ece_and_nll(logits_batch, labels, temperature=cand)
        if nll < best_nll:
            best_nll = nll
            best_t = cand
    lo = max(0.1, best_t - 0.15)
    hi = best_t + 0.15
    for step in range(61):
        cand = lo + (hi - lo) * (step / 60.0)
        _, nll = compute_ece_and_nll(logits_batch, labels, temperature=cand)
        if nll < best_nll:
            best_nll = nll
            best_t = cand
    return best_t
