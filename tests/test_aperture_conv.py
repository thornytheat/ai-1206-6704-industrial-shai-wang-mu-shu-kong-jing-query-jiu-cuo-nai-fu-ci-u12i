"""Unit tests for Tyler/ASTM/ISO aperture conversion and largest-remainder allocation."""

from __future__ import annotations

import unittest
from decimal import Decimal
from pathlib import Path

from sieve_mesh_query.aperture_conv import (
    ApertureConversionError,
    ApertureConversionService,
)


class TestApertureConv(unittest.TestCase):
    def setUp(self) -> None:
        cfg = Path(__file__).resolve().parents[1] / "configs" / "sieve_standards.json"
        self.service = ApertureConversionService(standards_path=cfg)

    def test_exact_200_mesh_open_area_decimal(self) -> None:
        spec = self.service.convert(mesh_count=200.0, weave_pattern="plain_weave")
        self.assertFalse(spec.interpolated)
        self.assertEqual(spec.aperture_um, Decimal("75.00"))
        self.assertEqual(spec.wire_diameter_um, Decimal("53.00"))
        # (75 / (75 + 53))^2 * 100 = 34.3323
        self.assertEqual(spec.open_area_pct, Decimal("34.3323"))
        self.assertIsNone(spec.consistency_warning)

    def test_log_linear_interpolation_intermediate_mesh_and_micron(self) -> None:
        spec_mesh = self.service.convert(mesh_count=175.0, weave_pattern="twill_weave")
        self.assertTrue(spec_mesh.interpolated)
        self.assertGreater(spec_mesh.aperture_um, Decimal("75.00"))
        self.assertLess(spec_mesh.aperture_um, Decimal("106.00"))

        spec_um = self.service.convert(aperture_um=90.0, weave_pattern="plain_weave")
        self.assertTrue(spec_um.interpolated)
        self.assertGreater(spec_um.tyler_mesh, Decimal("150.00"))
        self.assertLess(spec_um.tyler_mesh, Decimal("200.00"))

    def test_weave_pattern_reduces_open_area_proportionally(self) -> None:
        plain = self.service.convert(mesh_count=200.0, weave_pattern="平纹编织")
        twill = self.service.convert(mesh_count=200.0, weave_pattern="斜纹编织")
        dutch = self.service.convert(mesh_count=200.0, weave_pattern="dutch_twill")
        self.assertGreater(plain.open_area_pct, twill.open_area_pct)
        self.assertGreater(twill.open_area_pct, dutch.open_area_pct)

    def test_mesh_micron_conflict_emits_warning(self) -> None:
        spec = self.service.convert(mesh_count=200.0, aperture_um=150.0)
        self.assertIsNotNone(spec.consistency_warning)
        self.assertIn("MESH_MICRON_CONFLICT", spec.consistency_warning or "")

    def test_largest_remainder_deck_throughput_conserves_exact_sum(self) -> None:
        d1 = self.service.convert(mesh_count=100.0, weave_pattern="plain_weave")
        d2 = self.service.convert(mesh_count=200.0, weave_pattern="twill_weave")
        d3 = self.service.convert(mesh_count=325.0, weave_pattern="dutch_twill")
        for total in (7, 1013, 10000):
            plan = self.service.allocate_deck_throughput(
                total_units=total,
                deck_specs=[("coarse", d1), ("mid", d2), ("fine", d3)],
            )
            self.assertEqual(sum(plan.allocations), total)
            self.assertEqual(plan.allocations[0], max(plan.allocations))

    def test_invalid_inputs_raise_conversion_error(self) -> None:
        with self.assertRaises(ApertureConversionError):
            self.service.convert(mesh_count=None, aperture_um=None)
        with self.assertRaises(ApertureConversionError):
            self.service.convert(mesh_count=-50.0)
        with self.assertRaises(ApertureConversionError):
            self.service.convert(mesh_count=200.0, wire_diameter_um=0.0)


if __name__ == "__main__":
    unittest.main()
