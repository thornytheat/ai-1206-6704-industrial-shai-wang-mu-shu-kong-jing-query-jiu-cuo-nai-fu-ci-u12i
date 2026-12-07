"""Unit tests for shifted LogSumExp, Decimal unity, ECE temperature fit, and OOD gate."""

from __future__ import annotations

import math
import unittest
from decimal import Decimal
from pathlib import Path

from sieve_mesh_query.sieve_prob_cal import CalibrationError, SieveProbCalService


class TestSieveProbCal(unittest.TestCase):
    def setUp(self) -> None:
        cfg = Path(__file__).resolve().parents[1] / "configs" / "sieve_standards.json"
        self.cal = SieveProbCalService(standards_path=cfg)

    def test_shifted_logsumexp_stable_at_extreme_500_logits(self) -> None:
        extreme = [500.0, 498.5, -500.0, -499.0]
        out = self.cal.calibrate(extreme, domain_token_ratio=1.0, temperature_override=1.0)
        self.assertTrue(all(math.isfinite(p) for p in out.calibrated_probs))
        self.assertTrue(math.isfinite(out.logsumexp_value))
        ref_lse = 500.0 + math.log(1.0 + math.exp(-1.5) + math.exp(-1000.0) + math.exp(-999.0))
        self.assertLess(abs(out.logsumexp_value - ref_lse), 1e-9)
        ref_p0 = 1.0 / (1.0 + math.exp(-1.5))
        self.assertLess(abs(out.calibrated_probs[0] - ref_p0), 1e-6)

    def test_decimal_probs_strictly_sum_to_unity(self) -> None:
        for logits in (
            [3.1, 3.1, 3.1],
            [4.2, 2.9, 1.4, -0.5],
            [-500.0, -500.5, -501.0],
        ):
            out = self.cal.calibrate(logits, domain_token_ratio=1.0)
            self.assertTrue(out.unity_verified)
            total = sum((Decimal(p) for p in out.decimal_probs), Decimal("0.000000"))
            self.assertEqual(total, Decimal("1.000000"))

    def test_temperature_scaling_reduces_ece_on_overconfident_logits(self) -> None:
        logits_batch = [
            (6.0, 1.0, 0.2),
            (5.5, 1.2, 0.3),
            (3.2, 1.8, 0.2),
            (5.0, 0.8, 0.4),
            (2.8, 1.6, 0.3),
            (5.2, 1.0, 0.2),
            (3.0, 1.9, 0.4),
            (2.9, 1.7, 0.5),
            (5.4, 0.9, 0.1),
            (3.1, 1.8, 0.3),
        ]
        labels = [0, 0, 1, 0, 1, 0, 1, 1, 0, 0]
        report = self.cal.fit_temperature(logits_batch, labels)
        self.assertGreater(report.optimal_temperature, 1.2)
        self.assertLess(report.ece_after, report.ece_before)
        self.assertLess(report.nll_after, report.nll_before)

    def test_helmholtz_free_energy_rejects_flat_ood_logits(self) -> None:
        ood = self.cal.calibrate([0.18, 0.14, 0.11, 0.09], domain_token_ratio=0.5)
        self.assertTrue(ood.is_ood)
        self.assertIn("HIGH_FREE_ENERGY", ood.ood_reason or "")

    def test_low_domain_coverage_triggers_ood_even_with_sharp_logits(self) -> None:
        ood = self.cal.calibrate([4.5, 1.0, 0.2, -1.0], domain_token_ratio=0.0)
        self.assertTrue(ood.is_ood)
        self.assertIn("LOW_DOMAIN_COVERAGE", ood.ood_reason or "")

        in_domain = self.cal.calibrate([4.2, 2.9, 1.4, -0.5], domain_token_ratio=0.85)
        self.assertFalse(in_domain.is_ood)
        self.assertIsNone(in_domain.ood_reason)

    def test_empty_or_non_finite_logits_raise_calibration_error(self) -> None:
        with self.assertRaises(CalibrationError):
            self.cal.calibrate([])
        with self.assertRaises(CalibrationError):
            self.cal.calibrate([1.0, float("nan"), 0.5])
        with self.assertRaises(CalibrationError):
            self.cal.calibrate([1.0, 0.5], temperature_override=0.0)


if __name__ == "__main__":
    unittest.main()
